"""Fetch notices from the two official public feeds. Neither needs an API key.

SAM.gov    the daily "Contract Opportunities" extract (every active notice, ~215 MB CSV)
Grants.gov the public search API, which carries research BAAs that award grants or agreements
"""

from __future__ import annotations

import csv
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests

from .classify import SKIP_TYPES, classify
from .db import norm

SAM_CSV = "https://falextracts.s3.amazonaws.com/Contract%20Opportunities/datagov/ContractOpportunitiesFullCSV.csv"
GRANTS_SEARCH = "https://api.grants.gov/v1/api/search2"
GRANTS_DETAIL = "https://api.grants.gov/v1/api/fetchOpportunity"
GRANTS_VIEW = "https://www.grants.gov/search-results-detail/{}"
GRANTS_KEYWORDS = ("broad agency announcement", "BAA", "research announcement", "commercial solutions opening", "office-wide", "ROSES")

_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_DATE = rf"(\d{{1,2}}\s+{_MONTH}\s+\d{{4}}|{_MONTH}\s+\d{{1,2}},?\s+\d{{4}})"
OPEN_UNTIL = re.compile(
    rf"(?:open|effective|remain(?:s)?(?: open)?|accepted|valid)\b[^.;]{{0,60}}?\b(?:until|through|thru)\s+(?:\w+,\s+)?{_DATE}", re.I)


def session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = "baa-library/1.0"
    s.mount("https://", requests.adapters.HTTPAdapter(
        max_retries=requests.adapters.Retry(4, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                                            allowed_methods=None)))
    return s


def text_of(value: str) -> str:
    value = re.sub(r"(?i)<\s*(br|/p|/li|/div)[^>]*>", "\n", value or "")
    value = html.unescape(html.unescape(re.sub(r"<[^>]+>", " ", value)))
    return re.sub(r"[ \t\xa0]+", " ", re.sub(r"\s*\n\s*", "\n", value)).strip()


def parse_day(value: str) -> str:
    value = re.sub(r"\s+", " ", (value or "").replace(".", "").replace(",", " ")).strip()
    for v, fmts in ((value, ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%m/%d/%Y")),
                    (" ".join(value.split()[:3]), ("%b %d %Y",))):
        for f in fmts:
            try:
                return datetime.strptime(v, f).date().isoformat()
            except ValueError:
                pass
    return ""


def stated_deadline(text: str) -> str:
    """Latest 'open until <date>' in the text, for notices with no response date."""
    return max((parse_day(m) for m in OPEN_UNTIL.findall(text or "")), default="")


# --- SAM.gov ---------------------------------------------------------------

def download_sam(s: requests.Session, cache: Path, log=print) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    out, tag = cache / "sam_extract.csv", cache / "sam_extract.etag"
    head = s.head(SAM_CSV, timeout=60)
    head.raise_for_status()
    etag = head.headers.get("ETag", "")
    if out.exists() and tag.exists() and tag.read_text() == etag:
        log("SAM.gov extract unchanged since last refresh")
        return out
    log(f"Downloading SAM.gov extract ({int(head.headers['Content-Length']) / 1e6:.0f} MB, {head.headers.get('Last-Modified')})")
    tmp = out.with_suffix(".part")
    with s.get(SAM_CSV, stream=True, timeout=120) as r, tmp.open("wb") as f:
        r.raise_for_status()
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    if tmp.stat().st_size != int(head.headers["Content-Length"]):
        raise IOError("SAM.gov extract download was cut short; run refresh again")
    tmp.replace(out)
    tag.write_text(etag)
    return out


def read_sam(path: Path) -> list[dict]:
    """One record per solicitation, built from all of its notices."""
    csv.field_size_limit(1 << 30)
    groups: dict[str, list[tuple[str, str, dict]]] = {}
    with path.open(encoding="cp1252", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            if any(t in (r["Type"] or "").lower() for t in SKIP_TYPES):
                continue
            kind, why = classify(r["Title"], r["Sol#"], r["Description"], r["Type"])
            if kind:
                # Some notices carry no solicitation number; the same title from the same office is one entry.
                groups.setdefault(norm(r["Sol#"]) or _title_key(r), []).append((kind, why, r))
    numbered = {_title_key(rows[0][2]): k for k, rows in groups.items() if not k.startswith("TITLE:")}
    for k in [k for k in groups if k.startswith("TITLE:") and k in numbered]:
        groups[numbered[k]] += groups.pop(k)
    return [_merge_sam(key, rows) for key, rows in groups.items()]


def _title_key(r: dict) -> str:
    return f"TITLE:{norm(r['Sub-Tier'])[:20]}:{norm(r['Title'])[:80]}"


def _merge_sam(key: str, rows: list) -> dict:
    rows.sort(key=lambda x: x[2]["PostedDate"], reverse=True)
    real = [x for x in rows if x[0] != "MENTION"] or rows
    kind, why, r = real[0]
    longest = max((x[2]["Description"] or "" for x in real), key=len)
    stated = max((stated_deadline(x[2]["Description"]) for x in real), default="")
    # Umbrella and call notices are often posted together; the umbrella has the later date.
    deadline = max(x[2]["ResponseDeadLine"][:10] for x in real if x[2]["PostedDate"][:10] == r["PostedDate"][:10])
    return {
        "key": key, "number": r["Sol#"].strip() or r["NoticeId"], "title": r["Title"].strip(), "kind": kind, "why": why,
        "agency": (r["Sub-Tier"] or r["Department/Ind.Agency"] or "").strip(), "office": (r["Office"] or "").strip(),
        "posted_first": min(x[2]["PostedDate"] for x in rows)[:10], "posted_latest": r["PostedDate"][:10],
        "deadline": deadline or stated,
        "deadline_basis": "response date" if deadline else "stated in description" if stated else "",
        "naics": r["NaicsCode"], "psc": r["ClassificationCode"], "set_aside": r["SetASide"], "eligibility": "",
        "contact": " ".join(x for x in (r["PrimaryContactFullname"], r["PrimaryContactEmail"]) if x),
        "summary": text_of(longest), "sam_id": r["NoticeId"], "sam_ids": " ".join(x[2]["NoticeId"] for x in real),
        "grants_id": "", "url": r["Link"], "sources": "SAM.gov", "forecast": False,
    }


# --- Grants.gov ------------------------------------------------------------

def _post(s, url, body):
    r = s.post(url, json=body, timeout=90)
    r.raise_for_status()
    data = r.json()
    if data.get("errorcode"):
        raise IOError(f"Grants.gov: {data.get('msg')}")
    return data["data"]


def fetch_grants(s: requests.Session, log=print) -> list[dict]:
    hits: dict[str, dict] = {}
    for kw in GRANTS_KEYWORDS:
        data = _post(s, GRANTS_SEARCH, {"keyword": kw, "oppStatuses": "posted|forecasted", "rows": 5000})
        for h in data["oppHits"]:
            hits[str(h["id"])] = h
        if len(data["oppHits"]) < data["hitCount"]:
            log(f"Grants.gov returned {len(data['oppHits'])} of {data['hitCount']} hits for {kw!r}")
    log(f"Grants.gov: reading details for {len(hits)} possible matches")

    def one(gid):
        time.sleep(0.15)
        try:
            return gid, _post(s, GRANTS_DETAIL, {"opportunityId": int(gid)})
        except Exception as exc:
            return gid, exc

    out, failed = [], 0
    with ThreadPoolExecutor(4) as pool:
        for gid, d in pool.map(one, hits):
            if isinstance(d, Exception):
                failed += 1
                continue
            rec = _grants_record(gid, hits[gid], d)
            if rec:
                out.append(rec)
    if failed:
        log(f"WARNING: {failed} Grants.gov details could not be read")
    return out


def _grants_record(gid: str, hit: dict, d: dict) -> dict | None:
    syn = d.get("synopsis") or d.get("forecast") or {}
    desc = text_of(syn.get("synopsisDesc") or syn.get("forecastDesc") or "")
    title, number = html.unescape(hit["title"]).strip(), (hit["number"] or "").strip()
    files = [a for folder in d.get("synopsisAttachmentFolders") or [] for a in folder.get("synopsisAttachments") or []]
    kind, why = classify(title, number, desc)
    if not kind:
        # The announcement itself is often only named in the attachment's file name.
        if any(re.search(r"\bBAA\b|broad agency", f"{a.get('fileName', '')} {a.get('fileDescription', '')}".replace("_", " "), re.I) for a in files):
            kind, why = "BAA", "attachment name"
        else:
            return None
    closes, stated = parse_day(hit.get("closeDate", "")), stated_deadline(desc)
    elig = "; ".join(e.get("description", "") for e in syn.get("applicantTypes") or [])
    return {
        "key": norm(number) or f"GRANTS{gid}", "number": number or gid, "title": title, "kind": kind, "why": why,
        "agency": hit.get("agency") or "", "office": hit.get("agencyCode") or "",
        "posted_first": parse_day(hit.get("openDate", "")),
        "posted_latest": parse_day(syn.get("lastUpdatedDate") or "") or parse_day(hit.get("openDate", "")),
        "deadline": closes or stated,
        "deadline_basis": "response date" if closes else "stated in description" if stated else "",
        "naics": "", "psc": "", "set_aside": "", "eligibility": elig,
        "contact": re.sub(r"\s+", " ", f"{syn.get('agencyContactName') or ''} {syn.get('agencyContactEmail') or ''}").strip(),
        "summary": desc, "sam_id": "", "sam_ids": "", "grants_id": gid, "url": GRANTS_VIEW.format(gid),
        "sources": "Grants.gov", "forecast": hit.get("oppStatus") == "forecasted",
    }

"""Update the catalog from the public feeds and write catalog/baas.csv."""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta

from .db import DATA, ROOT, norm, rebuild_heads
from .sources import download_sam, fetch_grants, read_sam, session

STALE_DAYS = 3 * 365
CATALOG = ROOT / "catalog" / "baas.csv"
OVERRIDES = ROOT / "catalog" / "overrides.json"  # {solicitation number: kind}, for the few the rules get wrong
CSV_FIELDS = ["number", "title", "kind", "status", "deadline", "deadline_basis", "agency", "office",
              "posted_first", "posted_latest", "naics", "set_aside", "eligibility", "sources", "url"]


def status_of(rec: dict, today: date) -> str:
    """open | rolling (no deadline given) | stale (no deadline, quiet for 3 years) | forecast | closed"""
    if rec["deadline"]:
        if rec["deadline"] < today.isoformat():
            return "closed"
        return "forecast" if rec.get("forecast") else "open"
    if rec.get("forecast"):
        return "forecast"
    if rec["posted_latest"] and rec["posted_latest"] < (today - timedelta(days=STALE_DAYS)).isoformat():
        return "stale"
    return "rolling"


def merge(sam: dict, other: dict) -> dict:
    """Same solicitation on both sites: SAM.gov leads, the other fills gaps."""
    out = dict(sam)
    if sam["kind"] == "MENTION" and other["kind"] != "MENTION":
        out["kind"], out["why"] = other["kind"], other["why"]
    for k, v in other.items():
        if not out.get(k):
            out[k] = v
    if len(other["summary"]) > len(sam["summary"]):
        out["summary"] = other["summary"]
    if other["deadline"] > (sam["deadline"] or ""):
        out["deadline"], out["deadline_basis"] = other["deadline"], f"{other['deadline_basis']} ({other['sources']})"
    if not other.get("forecast"):
        out["forecast"] = False
    out["posted_first"] = min(filter(None, (sam["posted_first"], other["posted_first"])), default="")
    out["posted_latest"] = max(sam["posted_latest"], other["posted_latest"])
    out["sources"] = f"{sam['sources']} + {other['sources']}"
    return out


def store(con, records: list[dict], today: date) -> dict:
    """Upsert records. Entries that vanished from the feeds are kept and marked closed."""
    seen = {r["key"]: r["first_seen"] for r in con.execute("SELECT key, first_seen FROM opps")}
    cols = [c[1] for c in con.execute("PRAGMA table_info(opps)")]
    new = []
    for r in records:
        row = dict(r, status=status_of(r, today), first_seen=seen.get(r["key"], today.isoformat()), last_seen=today.isoformat())
        if r["key"] not in seen and r["kind"] != "MENTION":
            new.append(row)
        con.execute(f"INSERT OR REPLACE INTO opps({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [row.get(c, "") for c in cols])
    keys = {r["key"] for r in records}
    gone = [k for k in seen if k not in keys]
    con.executemany("UPDATE opps SET status='closed' WHERE key=?", [(k,) for k in gone])
    rebuild_heads(con)
    con.execute("INSERT OR REPLACE INTO meta VALUES('refreshed',?)", (today.isoformat(),))
    con.commit()
    return {"new": new, "gone": gone, "first_run": not seen}


def write_catalog(con) -> int:
    rows = con.execute("SELECT * FROM opps WHERE kind!='MENTION' ORDER BY agency, number").fetchall()
    with CATALOG.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_FIELDS)
        w.writerows([r[c] for c in CSV_FIELDS] for r in rows)
    return len(rows)


def run(con, log=print) -> dict:
    today, s = date.today(), session()
    # Fetch everything before touching the database, so a failed feed can't mark entries closed.
    sam = read_sam(download_sam(s, DATA / "cache", log))
    log(f"SAM.gov: {sum(r['kind'] != 'MENTION' for r in sam)} announcements, {sum(r['kind'] == 'MENTION' for r in sam)} mentions")
    grants = fetch_grants(s, log)
    log(f"Grants.gov: {sum(r['kind'] != 'MENTION' for r in grants)} announcements")
    merged = {r["key"]: r for r in sam}
    for r in grants:
        merged[r["key"]] = merge(merged[r["key"]], r) if r["key"] in merged else r
    for number, kind in json.loads(OVERRIDES.read_text(encoding="utf-8")).items():
        if norm(number) in merged:
            merged[norm(number)].update(kind=kind, why="manual override")
    result = store(con, list(merged.values()), today)
    try:
        result["catalog"] = write_catalog(con)
    except PermissionError:  # open in Excel; the database is already updated, so carry on
        result["catalog"] = con.execute("SELECT count(*) FROM opps WHERE kind!='MENTION'").fetchone()[0]
        log(f"WARNING {CATALOG.name} is open in another program, so that file was not updated")
    return result

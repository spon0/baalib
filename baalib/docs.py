"""Download the announcement documents and index them page by page.

Only files the site marks as public are fetched: anything access-restricted or
export-controlled is recorded in the documents table but never downloaded.
"""

from __future__ import annotations

import logging
import re
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

from .db import DATA, ROOT
from .sources import GRANTS_DETAIL, _post, session

SAM_LIST = "https://sam.gov/api/prod/opps/v3/opportunities/{}/resources"
SAM_FILE = "https://sam.gov/api/prod/opps/v3/opportunities/resources/files/{}/download"
GRANTS_FILE = "https://apply07.grants.gov/grantsws/rest/opportunity/att/download/{}"
logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # very chatty about fonts

TEXT_TYPES = (".pdf", ".docx", ".pptx", ".txt")
MAX_MB = 40
CHUNK = 1100


def clean(name: str, limit: int = 100) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").strip(" .")
    stem, dot, ext = name.rpartition(".")
    return f"{stem[:limit]}.{ext}" if dot else name[:limit] or "unnamed"


def list_sam(s, notice_id: str) -> list[dict]:
    r = s.get(SAM_LIST.format(notice_id), headers={"Accept": "application/hal+json"}, timeout=60)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    out = []
    for group in (r.json().get("_embedded") or {}).get("opportunityAttachmentList") or []:
        for a in group.get("attachments") or []:
            if a.get("type") != "file" or a.get("deletedFlag") == "1":
                continue
            public = a.get("accessLevel") == "public" and a.get("exportControlled") == "0" and a.get("explicitAccess") == "0"
            out.append({"source_id": f"sam:{a['resourceId']}", "name": a["name"], "bytes": a.get("size") or 0,
                        "url": SAM_FILE.format(a["resourceId"]), "restricted": not public})
    return out


def list_grants(s, grants_id: str) -> list[dict]:
    d = _post(s, GRANTS_DETAIL, {"opportunityId": int(grants_id)})
    return [{"source_id": f"grants:{a['id']}", "name": a["fileName"], "bytes": a.get("fileLobSize") or 0,
             "url": GRANTS_FILE.format(a["id"]), "restricted": False}
            for folder in d.get("synopsisAttachmentFolders") or [] for a in folder.get("synopsisAttachments") or []]


def list_files(s, opp) -> list[dict]:
    files = []
    # The newest notice normally carries the full current set; look back if it has none.
    for nid in (opp["sam_ids"] or "").split()[:4]:
        files = list_sam(s, nid)
        if files:
            break
    if opp["grants_id"]:
        have = {(f["name"].lower(), f["bytes"]) for f in files}
        files += [f for f in list_grants(s, opp["grants_id"]) if (f["name"].lower(), f["bytes"]) not in have]
    return files


def _xml_text(data: bytes, para: str) -> str:
    out = []
    for p in ElementTree.fromstring(data).iter():
        if p.tag.endswith("}" + para):
            out.append("".join(t.text or "" for t in p.iter() if t.tag.endswith("}t")))
    return "\n".join(x for x in out if x.strip())


def extract(path: Path) -> list[tuple[int, str]]:
    """[(page number, text)]. Word files have no fixed pages, so they come back as page 0."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        return [(i, p.extract_text() or "") for i, p in enumerate(PdfReader(path).pages, 1)]
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            return [(0, _xml_text(z.read("word/document.xml"), "p"))]
    if ext == ".pptx":
        with zipfile.ZipFile(path) as z:
            slides = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
            return [(int(re.search(r"(\d+)\.xml", n)[1]), _xml_text(z.read(n), "p")) for n in slides]
    return [(0, path.read_text(encoding="utf-8", errors="replace"))]


def chunks(text: str) -> list[str]:
    """Split into passages of about CHUNK characters, breaking at sentence ends."""
    # Lone surrogates from damaged PDFs cannot be stored as UTF-8.
    text = re.sub(r"\s+", " ", text.encode("utf-8", "ignore").decode()).strip()
    out = []
    while len(text) > CHUNK * 1.4:
        cut = text.rfind(". ", CHUNK // 2, CHUNK)
        cut = cut + 1 if cut > 0 else (text.rfind(" ", 0, CHUNK) if " " in text[:CHUNK] else CHUNK)
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    return out + [text] if text else out


def _fetch(s, f: dict, path: Path) -> str:
    if path.exists() and path.stat().st_size:
        return ""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    size = 0
    with s.get(f["url"], stream=True, timeout=180) as r:
        r.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in r.iter_content(1 << 16):
                size += len(chunk)
                if size > MAX_MB * 1e6:
                    break
                fh.write(chunk)
    if size > MAX_MB * 1e6:
        tmp.unlink()
        return f"skipped: over {MAX_MB} MB"
    tmp.replace(path)
    return ""


def index_file(con, key: str, f: dict, path: Path | None, status: str) -> None:
    pages = []
    if path and not status:
        try:
            pages = [(n, c) for n, t in extract(path) for c in chunks(t)]
            status = "indexed" if pages else "no text (scanned?)"
        except Exception as exc:
            status = f"unreadable: {type(exc).__name__}"
    old = con.execute("SELECT id FROM documents WHERE key=? AND source_id=?", (key, f["source_id"])).fetchone()
    if old:
        con.execute("DELETE FROM passages WHERE doc_id=?", (old["id"],))
        con.execute("DELETE FROM documents WHERE id=?", (old["id"],))
    cur = con.execute(
        "INSERT INTO documents(key,source_id,name,url,path,bytes,pages,chars,status,added) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (key, f["source_id"], f["name"], f["url"], path.relative_to(ROOT).as_posix() if path and path.exists() else "",
         f["bytes"], max((n for n, _ in pages), default=0), sum(len(t) for _, t in pages), status, date.today().isoformat()))
    con.executemany("INSERT INTO passages(text,key,doc_id,page) VALUES(?,?,?,?)", [(t, key, cur.lastrowid, n) for n, t in pages])


def add_local(con, key: str, src: Path) -> str:
    """File a document you downloaded yourself, for agencies that host the text on their own site."""
    path = DATA / "docs" / clean(key, 50) / clean(src.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != path.resolve():
        shutil.copyfile(src, path)
    index_file(con, key, {"source_id": f"local:{src.name}", "name": src.name, "url": "", "bytes": path.stat().st_size}, path, "")
    con.commit()
    return con.execute("SELECT status FROM documents WHERE key=? AND source_id=?", (key, f"local:{src.name}")).fetchone()[0]


def run(con, log=print) -> dict:
    s = session()
    opps = con.execute("SELECT * FROM opps WHERE kind!='MENTION' AND status IN ('open','rolling','forecast')").fetchall()
    done = {(r["key"], r["source_id"]) for r in con.execute(
        "SELECT key, source_id FROM documents WHERE status NOT LIKE 'failed%' AND status!='unreadable: DependencyError'")}
    stats = {"listed": 0, "restricted": 0, "failed": 0, "added": 0}

    def gather(opp):
        time.sleep(0.2)
        try:
            files = list_files(s, opp)
        except Exception as exc:
            return opp, None, str(exc)[:150]
        got = []
        for f in files:
            if (opp["key"], f["source_id"]) in done:
                continue
            path, status = None, ""
            if f["restricted"]:
                status = "restricted: not downloaded"
            elif not f["name"].lower().endswith(TEXT_TYPES):
                status = "not a text document: link only"
            elif f["bytes"] > MAX_MB * 1e6:
                status = f"skipped: over {MAX_MB} MB"
            else:
                sid = re.sub(r"\W", "", f["source_id"].split(":")[1])[:8]
                path = DATA / "docs" / clean(opp["number"], 50) / f"{sid}_{clean(f['name'])}"
                try:
                    status = _fetch(s, f, path)
                except Exception as exc:
                    status = f"failed: {type(exc).__name__}"
            got.append((f, path, status))
        return opp, (files, got), ""

    with ThreadPoolExecutor(4) as pool:
        for i, (opp, res, err) in enumerate(pool.map(gather, opps), 1):
            if res is None:
                stats["failed"] += 1
                log(f"  {opp['number']}: could not list files ({err})")
                continue
            files, got = res
            stats["listed"] += len(files)
            for f, path, status in got:
                stats["restricted"] += status.startswith("restricted")
                stats["failed"] += status.startswith("failed")
                stats["added"] += 1
                index_file(con, opp["key"], f, path, status)
            # Superseded files (an old amendment, say) should not turn up in searches.
            keep = {f["source_id"] for f in files}
            for r in con.execute("SELECT id, source_id FROM documents WHERE key=?", (opp["key"],)).fetchall():
                if files and r["source_id"] not in keep and not r["source_id"].startswith("local:"):
                    con.execute("DELETE FROM passages WHERE doc_id=?", (r["id"],))
                    con.execute("DELETE FROM documents WHERE id=?", (r["id"],))
            con.commit()
            if i % 25 == 0:
                log(f"  {i}/{len(opps)} announcements")
    return stats

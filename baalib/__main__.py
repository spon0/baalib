"""python -m baalib {refresh, search, match, show, stats}"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import textwrap
from datetime import date
from pathlib import Path

from . import db, docs, query, refresh


def _due(o) -> str:
    if not o["deadline"]:
        return {"stale": "no deadline, quiet 3+ years", "forecast": "forecast"}.get(o["status"], "no deadline listed")
    days = (date.fromisoformat(o["deadline"]) - date.today()).days
    return f"{o['deadline']} ({days} days)" if days >= 0 else f"closed {o['deadline']}"


def _head(n, o, score="") -> None:
    print(f"\n{n}. {score}{o['title'][:110]}\n   {o['kind']} {o['number']} | {o['agency'][:45]} | due {_due(o)}\n   {o['url']}")


def _passage(text, doc, page, width=100) -> None:
    where = f"{doc[:60]}{f', p.{page}' if page else ''}" if doc else "summary"
    print(textwrap.fill(" ".join(text.split())[:420], width, initial_indent="   > ", subsequent_indent="     ") + f"\n     [{where}]")


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="baalib", description="Searchable library of federal BAAs.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("refresh", help="update from SAM.gov and Grants.gov, then fetch new documents")
    r.add_argument("--no-docs", action="store_true", help="update the catalog only")
    for name, arg, text in (("search", "query", "full-text search"), ("match", "profile", "rank announcements for a prototype")):
        s = sub.add_parser(name, help=text)
        s.add_argument(arg, nargs="+" if name == "search" else None)
        s.add_argument("-n", type=int, default=15, help="how many results")
        s.add_argument("--kind", action="append", type=str.upper, choices=["BAA", "CSO", "NRA", "SBIR", "CALL", "MENTION"], help="repeatable")
        s.add_argument("--closed", action="store_true", help="include closed and stale announcements")
        s.add_argument("--json", action="store_true", help="machine-readable output")
        if name == "match":
            s.add_argument("--csv", metavar="FILE", help="also save the ranking")
    s = sub.add_parser("add", help="index a document you downloaded yourself")
    s.add_argument("number")
    s.add_argument("file")
    s = sub.add_parser("show", help="everything about one announcement")
    s.add_argument("number")
    sub.add_parser("stats", help="what the library holds")
    a = p.parse_args(argv)
    con = db.connect()

    if a.cmd == "refresh":
        res = refresh.run(con)
        print(f"{res['catalog']} announcements in catalog/baas.csv; {len(res['new'])} new, {len(res['gone'])} no longer listed")
        if not res["first_run"]:
            for o in res["new"]:
                print(f"  NEW {o['number']}: {o['title'][:90]} (due {o['deadline'] or 'not listed'})")
        if not a.no_docs:
            print("Fetching documents...")
            d = docs.run(con)
            print(f"{d['added']} new files ({d['restricted']} restricted, not downloaded; {d['failed']} failed, retried next time)")
        return 0
    if not con.execute("SELECT 1 FROM opps LIMIT 1").fetchone():
        print("The library is empty. Run: python -m baalib refresh")
        return 1

    if a.cmd == "search":
        try:
            hits = query.search(con, " ".join(a.query), a.n, a.kind, a.closed)
        except db.sqlite3.OperationalError as exc:
            print(f"Could not read that query ({exc}). Quote phrases, and use OR / NOT in capitals.")
            return 2
        if a.json:
            print(json.dumps([{**h, "opp": dict(h["opp"])} for h in hits], indent=1))
            return 0
        for i, h in enumerate(hits, 1):
            _head(i, h["opp"])
            _passage(h["text"], h["doc"], h["page"])
        print(f"\n{len(hits)} shown" if hits else "No matches.")
    elif a.cmd == "match":
        prof = query.load_profile(a.profile)
        hits = query.match(con, prof, a.n, a.kind, a.closed)
        if a.csv:
            with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["score", "number", "title", "kind", "agency", "status", "deadline", "concepts", "best_document", "page", "summary_only", "url"])
                for h in hits:
                    o, b = h["opp"], (h["passages"] or [{"doc": "", "page": ""}])[0]
                    w.writerow([h["score"], o["number"], o["title"], o["kind"], o["agency"], o["status"], o["deadline"],
                                "; ".join(h["concepts"]), b["doc"], b["page"], "yes" if h["summary_only"] else "", o["url"]])
        if a.json:
            print(json.dumps([{**h, "opp": dict(h["opp"])} for h in hits], indent=1))
            return 0
        print(f"Best matches for {prof['name']}")
        for i, h in enumerate(hits, 1):
            _head(i, h["opp"], f"[{h['score']}] ")
            print(f"   concepts: {', '.join(h['concepts'])}")
            if h["summary_only"]:
                print("   ! summary only: the full text isn't in the library (see `show`, then `add`)")
            for b in h["passages"][:1]:
                _passage(b["text"], b["doc"], b["page"])
    elif a.cmd == "add":
        o = con.execute("SELECT * FROM opps WHERE key=?", (db.norm(a.number),)).fetchone()
        src = Path(a.file)
        if not o or not src.is_file():
            print("No such file." if o else "Not in the library: give the full solicitation number.")
            return 1
        print(f"{src.name} -> {o['number']}: {docs.add_local(con, o['key'], src)}")
    elif a.cmd == "show":
        o = con.execute("SELECT * FROM opps WHERE key=? OR key LIKE ? ORDER BY length(key) LIMIT 1",
                        (db.norm(a.number), f"%{db.norm(a.number)}%")).fetchone()
        if not o:
            print("Not in the library.")
            return 1
        _head(1, o)
        for k in ("status", "deadline_basis", "office", "posted_first", "posted_latest", "naics", "set_aside", "eligibility", "contact", "sources", "why"):
            if o[k]:
                print(f"   {k}: {o[k]}")
        print("\n" + textwrap.fill(o["summary"], 100, replace_whitespace=True) + "\n\nDocuments:")
        for d in con.execute("SELECT * FROM documents WHERE key=? ORDER BY name", (o["key"],)):
            print(f"  {d['name']} [{d['status']}] {d['path'] or d['url']}")
    else:
        n = lambda q: con.execute(q).fetchone()[0]
        print(f"Last refresh: {n('SELECT v FROM meta')}")
        for r in con.execute("SELECT kind, sum(status IN ('open','rolling','forecast')) live, count(*) n FROM opps GROUP BY kind ORDER BY live DESC"):
            print(f"  {r['kind']:<8} {r['live']:>4} live of {r['n']}")
        print(f"Documents: {n('SELECT count(*) FROM documents')}, passages: {n('SELECT count(*) FROM passages')}")
        for r in con.execute("SELECT status, count(*) n FROM documents GROUP BY status ORDER BY n DESC"):
            print(f"  {r['n']:>5} {r['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

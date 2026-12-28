"""Full-text search, and matching a prototype profile against every announcement."""

from __future__ import annotations

import re
import sqlite3
import tomllib
from collections import defaultdict
from pathlib import Path

from .db import ROOT

PROFILES = ROOT / "profiles"
LIVE = ("open", "rolling", "forecast")


def phrase(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def fts(query: str) -> str:
    """Plain words mean "all of these"; quotes, OR and NOT are passed through to SQLite."""
    if re.search(r'"|\bOR\b|\bNOT\b|\bAND\b|\bNEAR\(', query):
        return query
    return " ".join(phrase(w) for w in query.split())


def _opps(con, kinds=None, closed=False) -> dict[str, sqlite3.Row]:
    rows = con.execute("SELECT * FROM opps").fetchall()
    return {r["key"]: r for r in rows
            if (r["kind"] in kinds if kinds else r["kind"] != "MENTION") and (closed or r["status"] in LIVE)}


def search(con, query: str, limit=15, kinds=None, closed=False) -> list[dict]:
    """Best announcements for a query, each with its best passage. Title and summary hits rank higher."""
    q, opps, best = fts(query), _opps(con, kinds, closed), {}
    for r in con.execute("SELECT key, -bm25(heads, 8, 2, 1) s, snippet(heads, 1, '', '', ' ... ', 40) t FROM heads WHERE heads MATCH ?", (q,)):
        if r["key"] in opps:
            best[r["key"]] = {"opp": opps[r["key"]], "score": r["s"] * 1.5, "text": r["t"], "doc": "", "page": 0}
    top: dict = {}
    for r in con.execute("SELECT rowid, key, doc_id, page, -bm25(passages) s FROM passages WHERE passages MATCH ? ORDER BY s DESC", (q,)):
        if r["key"] in opps and r["key"] not in top:
            top[r["key"]] = r
    for key, r in top.items():
        text = con.execute("SELECT text FROM passages WHERE rowid=?", (r["rowid"],)).fetchone()[0]
        doc = con.execute("SELECT name FROM documents WHERE id=?", (r["doc_id"],)).fetchone()
        base = best.get(key, {"opp": opps[key], "score": 0})
        best[key] = {**base, "score": base["score"] + r["s"], "text": text, "doc": doc["name"] if doc else "", "page": r["page"]}
    return sorted(best.values(), key=lambda x: -x["score"])[:limit]


def load_profile(name: str) -> dict:
    path = Path(name) if name.endswith(".toml") else PROFILES / f"{name}.toml"
    if not path.exists():
        have = ", ".join(p.stem for p in PROFILES.glob("*.toml") if not p.stem.startswith("_"))
        raise SystemExit(f"No profile {path}. Available: {have}")
    return tomllib.loads(path.read_text(encoding="utf-8"))


def match(con, profile: dict, limit=20, kinds=None, closed=False) -> list[dict]:
    """Score every announcement 0-100 against a profile.

    50  how many of the profile's concepts meet in one passage (a real topic, not scattered words)
    25  concepts in the title and summary (what the announcement is mainly about)
    25  focus: the share of passages that combine two or more concepts, full marks at 15%.
        Without this, agency-wide announcements that mention everything outrank dedicated ones.
    Half the total concept weight in one place already earns full marks for that part.
    Announcements with no document text are scored on title and summary alone (50 at most), and flagged.
    """
    opps = _opps(con, kinds, closed)
    concepts = profile["concept"]
    full = sum(c["weight"] for c in concepts) / 2
    by_passage: dict = defaultdict(set)
    counts: dict = defaultdict(set)
    total = dict(con.execute("SELECT key, count(*) FROM passages GROUP BY key").fetchall())
    heads: dict = defaultdict(set)
    owner = {}
    for i, c in enumerate(concepts):
        q = " OR ".join(phrase(t) for t in c["terms"])
        for r in con.execute("SELECT rowid, key FROM passages WHERE passages MATCH ?", (q,)):
            if r["key"] in opps:
                by_passage[r["rowid"]].add(i)
                owner[r["rowid"]] = r["key"]
                counts[r["key"]].add(i)
        for r in con.execute("SELECT key FROM heads WHERE heads MATCH ?", ("{title summary}: (" + q + ")",)):
            if r["key"] in opps:
                heads[r["key"]].add(i)

    def weigh(ids):
        return min(1.0, sum(concepts[i]["weight"] for i in ids) / full)

    ranked: dict = defaultdict(list)
    for rowid, ids in by_passage.items():
        ranked[owner[rowid]].append((weigh(ids), len(ids), -rowid))
    out = []
    for key in set(ranked) | set(heads):
        top = sorted(ranked.get(key, []), reverse=True)[:3]
        if key in total:
            share = sum(n >= 2 for _, n, _ in ranked.get(key, [])) / total[key]
            score = 50 * (top[0][0] if top else 0) + 25 * weigh(heads[key]) + 25 * min(1, share / 0.15)
        else:
            score = 50 * weigh(heads[key])
        found = set(heads[key]) | set(counts[key])
        out.append({"opp": opps[key], "score": round(score), "summary_only": key not in total, "rows": [-t[2] for t in top],
                    "concepts": [concepts[i]["name"] for i in sorted(found, key=lambda i: -concepts[i]["weight"])]})
    out.sort(key=lambda x: (-x["score"], x["opp"]["deadline"] or "9999"))
    out = out[:limit]
    for m in out:
        m["passages"] = []
        for rowid in m.pop("rows"):
            p = con.execute("SELECT text, doc_id, page FROM passages WHERE rowid=?", (rowid,)).fetchone()
            d = con.execute("SELECT name, path FROM documents WHERE id=?", (p["doc_id"],)).fetchone()
            m["passages"].append({"text": p["text"], "doc": d["name"], "path": d["path"], "page": p["page"],
                                  "concepts": [concepts[i]["name"] for i in sorted(by_passage[rowid])]})
    return out

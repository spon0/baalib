"""SQLite storage. One row per solicitation; documents split into page-level passages."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "baa.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS opps(
  key TEXT PRIMARY KEY, number TEXT, title TEXT, kind TEXT, why TEXT, agency TEXT, office TEXT,
  status TEXT, posted_first TEXT, posted_latest TEXT, deadline TEXT, deadline_basis TEXT,
  naics TEXT, psc TEXT, set_aside TEXT, eligibility TEXT, contact TEXT, summary TEXT,
  sam_id TEXT, sam_ids TEXT, grants_id TEXT, url TEXT, sources TEXT, first_seen TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, key TEXT, source_id TEXT, name TEXT, url TEXT, path TEXT, bytes INTEGER,
  pages INTEGER, chars INTEGER, status TEXT, added TEXT, UNIQUE(key, source_id));
CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
  text, key UNINDEXED, doc_id UNINDEXED, page UNINDEXED, tokenize='porter unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS heads USING fts5(
  title, summary, agency, key UNINDEXED, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def norm(number: str) -> str:
    """Solicitation numbers appear with and without dashes; compare them bare."""
    return re.sub(r"[^A-Z0-9]", "", (number or "").upper())


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def rebuild_heads(con: sqlite3.Connection) -> None:
    con.execute("DELETE FROM heads")
    con.execute("INSERT INTO heads(title,summary,agency,key) SELECT title,summary,agency||' '||office,key FROM opps")

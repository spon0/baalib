import unittest
from datetime import date

from baalib import db, docs, query
from baalib.classify import classify
from baalib.refresh import merge, status_of, store
from baalib.sources import _merge_sam, stated_deadline


def rec(key, **kw):
    base = dict(key=key, number=key, title="T", kind="BAA", why="title", agency="A", office="", posted_first="2026-01-01",
                posted_latest="2026-01-01", deadline="2099-01-01", deadline_basis="response date", naics="", psc="", set_aside="",
                eligibility="", contact="", summary="", sam_id="", sam_ids="", grants_id="", url="", sources="SAM.gov", forecast=False)
    return {**base, **kw}


class Classify(unittest.TestCase):
    def kind(self, *a):
        return classify(*a)[0]

    def test_titles(self):
        self.assertEqual(self.kind("FY27 Long Range BAA", "N1", ""), "BAA")
        self.assertEqual(self.kind("Digital Twin Commercial Solutions Opening (CSO)", "H1", ""), "CSO")
        self.assertEqual(self.kind("ROSES 2025: A.17 Hydrosphere", "NNH25ZDA001N-HYDRO", ""), "NRA")

    def test_baa_named_only_in_description(self):
        d = "BAA ANNOUNCEMENT TYPE: Initial announcement BROAD AGENCY ANNOUNCEMENT (BAA) TITLE: Extreme Computing"
        self.assertEqual(self.kind("EXTREME COMPUTING", "FA875023S7004", d), "BAA")

    def test_not_a_baa(self):
        d = "This does not constitute a Request for Proposal, Broad Agency Announcement (BAA), or other solicitation."
        self.assertEqual(self.kind("Navy MH-60 update", "X", d), "MENTION")
        self.assertEqual(self.kind("Contract Security Officer (CSO) Services", "X", "Guards."), "")
        self.assertEqual(self.kind("BAA waiver", "X", "Buy American Act waiver"), "")

    def test_call_under_parent(self):
        self.assertEqual(self.kind("Area of Interest (AoI) - Dozer (CSO W912CH26S0001)", "X", "Under the Commercial Solutions Opening"), "CALL")

    def test_baa_posted_as_sources_sought(self):
        self.assertEqual(self.kind("Mentor Protege BAA", "X", "", "Sources Sought"), "BAA")


class Records(unittest.TestCase):
    def test_stated_deadline(self):
        self.assertEqual(stated_deadline("a BAA which is open and effective until 29 Aug 2028. Only white"), "2028-08-29")
        self.assertEqual(stated_deadline("no date"), "")

    def test_status(self):
        t = date(2026, 12, 28)
        self.assertEqual(status_of(rec("A", deadline="2026-12-28"), t), "open")
        self.assertEqual(status_of(rec("A", deadline="2026-12-27"), t), "closed")
        self.assertEqual(status_of(rec("A", deadline=""), t), "rolling")
        self.assertEqual(status_of(rec("A", deadline="", posted_latest="2019-01-01"), t), "stale")

    def test_merge_takes_later_deadline(self):
        m = merge(rec("A", deadline="2027-01-01"), rec("A", deadline="2028-01-01", grants_id="9", sources="Grants.gov"))
        self.assertEqual((m["deadline"], m["grants_id"], m["sources"]), ("2028-01-01", "9", "SAM.gov + Grants.gov"))

    def test_same_day_notices_use_latest_deadline(self):
        def row(posted, due):
            r = dict.fromkeys(["Title", "Sol#", "Sub-Tier", "Department/Ind.Agency", "Office", "NaicsCode", "ClassificationCode",
                               "SetASide", "PrimaryContactFullname", "PrimaryContactEmail", "NoticeId", "Link", "Description"], "x")
            return "CSO", "title", {**r, "PostedDate": posted, "ResponseDeadLine": due}
        m = _merge_sam("K", [row("2026-12-15 14:00", "2028-12-13"), row("2026-12-15 12:00", "2029-12-13"), row("2026-01-01 09:00", "2031-01-01")])
        self.assertEqual(m["deadline"], "2029-12-13")

    def test_store_tracks_new_and_gone(self):
        con = db.connect(":memory:")
        store(con, [rec("A"), rec("B")], date(2026, 1, 1))
        r = store(con, [rec("B"), rec("C")], date(2026, 1, 2))
        self.assertEqual(([x["key"] for x in r["new"]], r["gone"]), (["C"], ["A"]))
        self.assertEqual(con.execute("SELECT status FROM opps WHERE key='A'").fetchone()[0], "closed")
        self.assertEqual(con.execute("SELECT first_seen FROM opps WHERE key='B'").fetchone()[0], "2026-01-01")


class Matching(unittest.TestCase):
    def test_dedicated_beats_catch_all_and_missing_text_is_flagged(self):
        con = db.connect(":memory:")
        store(con, [rec("FOCUSED", title="Geospatial digital twin"), rec("BROAD"), rec("BARE", title="Geospatial tools")], date.today())
        hit = "geospatial digital twin of terrain"
        for key, texts in (("FOCUSED", [hit] * 3), ("BROAD", [hit] + ["biology"] * 60)):
            for t in texts:
                con.execute("INSERT INTO documents(key,source_id,name,path) VALUES(?,?,'d','')", (key, str(con.total_changes)))
                con.execute("INSERT INTO passages(text,key,doc_id,page) VALUES(?,?,last_insert_rowid(),1)", (t, key))
        prof = {"concept": [{"name": "g", "weight": 1, "terms": ["geospatial"]}, {"name": "t", "weight": 1, "terms": ["digital twin"]}]}
        hits = {h["opp"]["key"]: h for h in query.match(con, prof)}
        self.assertGreater(hits["FOCUSED"]["score"], hits["BROAD"]["score"])
        self.assertTrue(hits["BARE"]["summary_only"])
        self.assertFalse(hits["BROAD"]["summary_only"])

    def test_chunks_keep_all_words(self):
        text = "Sentence number one is here. " * 200
        parts = docs.chunks(text)
        self.assertGreater(len(parts), 1)
        self.assertEqual(" ".join(parts).split(), text.split())


if __name__ == "__main__":
    unittest.main()

# BAA Library

A searchable local copy of open federal Broad Agency Announcements and their close relatives, for checking any prototype against. No API keys needed.

```
.venv\Scripts\python -m baalib match gvt                      # rank announcements for a prototype
.venv\Scripts\python -m baalib match gvt --kind BAA --csv gvt.csv
.venv\Scripts\python -m baalib search "digital twin" terrain  # all words, in one passage
.venv\Scripts\python -m baalib search '"synthetic environment" OR "virtual testbed"'
.venv\Scripts\python -m baalib show W5J9CQ27S0001             # details and documents
.venv\Scripts\python -m baalib refresh                        # update, and list what's new
```

Setup on a new machine: `python -m venv .venv`, `.venv\Scripts\pip install -r requirements.txt`, then `refresh`. The first refresh downloads about 700 MB. Needs Python 3.11 or later.

## Adding a prototype

Copy `profiles/_template.toml` to `profiles/<name>.toml`, list 6-10 weighted concepts, and run `match <name>`. `match --json` and `search --json` give output other tools can read, or query `data/baa.sqlite` directly.

The score (0-100) is keyword-based and explained in `baalib/query.py`. Use it to decide what to read, not what to bid on.

## What's in it

| Kind | Meaning |
|---|---|
| BAA | Broad agency announcements, including office-wide and advanced research announcements |
| CSO | Commercial solutions openings: a different authority, but used the same way |
| NRA | NASA research announcements |
| SBIR | SBIR/STTR announcements |
| CALL | A specific call or area of interest under a parent BAA or CSO |
| MENTION | Notices that only refer to one. Hidden unless you pass `--kind MENTION` |

Status is `open`, `rolling` (no deadline given), `forecast`, `stale` (no deadline and quiet for 3 years) or `closed`. Closed entries are kept; add `--closed` to see them.

- `catalog/baas.csv`: the full list, in git, so changes between refreshes show up as a diff
- `catalog/overrides.json`: corrections for the few notices the rules misclassify
- `data/`: database and documents, not in git, rebuilt by `refresh`

## Sources and gaps

Notices come from the daily SAM.gov extract and the Grants.gov API; documents from both sites' public attachment links. The SAM.gov attachment links are the ones its website uses, not a documented API, so they could change.

- Files marked restricted or export-controlled are listed but never downloaded.
- **Some agencies host the text on their own site**, notably ERDC (erdcwerx.org). `match` flags these "summary only". Download the file in a browser, then `python -m baalib add <number> <file>`. Added files live in `data/`, so keep your own copy.
- Scanned PDFs have no searchable text (DIA's NeedipeDIA documents, for example).
- Deadlines are the ones on the notice. Always confirm in the announcement itself.
- Only announcements active when `refresh` runs are collected; earlier history isn't included.

Not covered, because they have no public feed. Check by hand:

| Where | What |
|---|---|
| [DIU open solicitations](https://www.diu.mil/work-with-us/open-solicitations) | Project calls under DIU's CSO |
| [IARPA](https://www.iarpa.gov/) | Programs using other transaction agreements, not BAAs |
| [DoD SBIR/STTR topics](https://www.dodsbirsttr.mil/topics-app/) | Individual topics (the parent announcement is here) |
| [NSPIRES](https://nspires.nasaprs.com/external/solicitations/solicitations.do?method=open) | Full text of NASA announcements |
| [DHS LRBAA](https://www.dhs.gov/science-and-technology/st-lrbaa) | Current topics (the parent BAA is here) |
| [Tradewinds](https://www.tradewindai.com/opportunities) | AI and data calls |

Tests: `.venv\Scripts\python -m unittest discover tests`

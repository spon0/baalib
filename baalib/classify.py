"""Decide whether a notice is a BAA (or a close relative), a call under one, or just mentions one.

Title searches are not enough: AFRL/RI, for example, posts BAAs whose titles never say "BAA".
Description searches alone are too loose: plenty of RFIs say "this is not a BAA".

kind      BAA   broad agency announcement (FAR 35.016), including office-wide and advanced research
          CSO   commercial solutions opening: a different authority, but used the same way
          NRA   (NASA) research announcement
          SBIR  SBIR/STTR announcement
          CALL  a specific call / area of interest issued under a parent BAA or CSO
          MENTION  only refers to a BAA/CSO; kept for auditing, hidden from searches
"""

from __future__ import annotations

import re

_P_BAA = r"(?:broad(?:[- ]based)?\s+agency\s+announcements?|\bs?BAA\b|advanced\s+research\s+announcement)"
_P_CSO = r"(?:commercial\s+solutions?\s+(?:opening|offering)s?|\bCSO\b)"
_P_NRA = r"(?:\bresearch\s+announcement\b)"
_ANY = rf"(?:{_P_BAA}|{_P_CSO}|{_P_NRA})"

T_BAA = re.compile(rf"{_P_BAA}|office[- ]wide", re.I)
N_BAA = re.compile(r"BAA", re.I)  # in a solicitation number
N_NRA = re.compile(r"^(?:NNH|80HQTR)\d\d", re.I)  # NASA HQ research announcements, e.g. ROSES elements
T_CSO = re.compile(r"commercial\s+solutions?\s+(?:open|offering)|continuous\s+commercial\s+solutions", re.I)
T_CSO_ABBR = re.compile(r"\bCSO\b")
T_NRA = re.compile(_P_NRA, re.I)
T_SBIR = re.compile(r"\b(SBIR|STTR)\b")
T_CALL = re.compile(
    r"call for solutions?|\bC4S\b|\bCFS\b|areas? of interest|\bAo[iI]\b|\bAOI\b|\bcall\s*(?:#|no\.?|number)?\s*\d|"
    r"\bappendix\s+[A-Z]\b|\btopic\s+(?:call|\d)", re.I)
T_RFI = re.compile(r"request for information|\bRFI\b|sources sought|market (?:survey|research)|industry day|proposers.? day", re.I)

D_PHRASE = re.compile(r"broad\s+agency\s+announ|commercial\s+solutions?\s+opening|research\s+announcement|35\.016", re.I)
D_NEG = re.compile(rf"\bnot\b[^.;]{{0,160}}?{_ANY}", re.I)
D_FORM = re.compile(r"(?:BAA|ARA)\s+ANNOUNCEMENT TYPE|BROAD AGENCY ANNOUNCEMENT(?: \(BAA\))?(?: TITLE)?:|"
                    r"ADVANCED RESEARCH ANNOUNCEMENT(?: \(ARA\))?(?: TITLE)?:", re.I)
D_SELF = re.compile(
    rf"\bthis\s+(?:\w+\s+){{0,6}}?(?:is|constitutes|serves|publication)\b[^.]{{0,90}}?{_ANY}"
    rf"|\bthis\s+(?:\w+\s+){{0,4}}?{_ANY}"
    rf"|\bissu(?:ing|ed)\s+(?:this|an?|the)\s+(?:\w+\s+){{0,5}}?{_ANY}"
    rf"|{_ANY}[^.]{{0,40}}\b(?:is|to)\s+(?:solicit|seek|to solicit)", re.I)
D_UNDER = re.compile(
    rf"(?:\bunder|against|derived from|associated with|parent solicitation|in support of an upcoming)\b[^.]{{0,140}}?{_ANY}", re.I)

SKIP_TYPES = ("award", "justification", "sale of surplus")


def _family(text: str) -> str:
    """Which family a description belongs to, by whichever name it uses first."""
    hits = [(m.start(), k) for k, p in (("BAA", _P_BAA), ("CSO", _P_CSO), ("NRA", _P_NRA))
            if (m := re.search(p, text, re.I))]
    return min(hits)[1] if hits else "BAA"


def classify(title: str, number: str, description: str, notice_type: str = "") -> tuple[str, str]:
    """Return (kind, why). kind is '' when the notice has nothing to do with BAAs."""
    title, number, desc = title or "", number or "", description or ""
    has_phrase = bool(D_PHRASE.search(desc))
    t_cso = bool(T_CSO.search(title) or (T_CSO_ABBR.search(title) and D_PHRASE.search(desc)))
    # "BAA" is also the Buy American Act, so a title hit must not be about that.
    t_baa = bool(T_BAA.search(title)) and not re.search(r"buy american", title + desc[:600], re.I)
    n_baa = bool(N_BAA.search(number)) and (has_phrase or t_baa)
    t_nra = (bool(T_NRA.search(title)) and "market research" not in title.lower()) or bool(N_NRA.search(number))
    in_title = t_baa or n_baa or t_cso or t_nra
    if not in_title and not has_phrase:
        return "", ""

    # Some offices post the BAA itself under the "Sources Sought" type, so a BAA title wins.
    if T_RFI.search(title) or ("sources sought" in notice_type.lower() and not t_baa):
        return "MENTION", "market research or event notice"
    if T_CALL.search(title) and not t_nra and (in_title or D_UNDER.search(desc)):
        return "CALL", "title names a call or area of interest"
    if in_title:
        if T_SBIR.search(title):
            return "SBIR", "title"
        kind = "CSO" if t_cso and not t_baa else "BAA" if (t_baa or n_baa) else "NRA"
        return kind, "title" if (t_baa or t_cso or T_NRA.search(title)) else "solicitation number"
    if D_FORM.search(desc):
        return "BAA", "description uses the BAA form"
    if D_NEG.search(desc):
        return "MENTION", "says it is not one"
    if D_SELF.search(desc):
        return ("SBIR" if T_SBIR.search(title) else _family(desc)), "description says it is one"
    if D_UNDER.search(desc):
        return "CALL", "issued under a parent announcement"
    return "MENTION", "only refers to one"

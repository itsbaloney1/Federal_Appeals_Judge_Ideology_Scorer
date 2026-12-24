"""
opinion_parser.py -- find the panel and the dissenters in a circuit opinion's text.

Replaces the dissent logic inside opinion_scraper.extract_judges_dissenters.  Two things changed:

 * Clause-level matching.  The old code flagged every panel judge named anywhere in a sentence that
   contained "dissent", so a header like "Opinion by Judge Smith; Dissent by Judge Jones" marked BOTH
   judges as dissenters.  Here the text is split on ';' / line breaks / sentence ends first, and only
   judges named in the same clause as the dissent word are flagged.
 * Whole-opinion scan.  The old code read only pages 1-3.  Many circuits do not mention the dissent
   on page 1, but every dissent starts with a header line such as
   "KETHLEDGE, Circuit Judge, dissenting."  Those headers are now looked for on every page.

Pure functions on text (no network, no PDF dependency) so they are easy to test.
"""
from __future__ import annotations

import re

_TITLE_WORDS = {"and", "honorable", "hon.", "hon", "judge", "justice", "chief", "circuit", "senior", "district", "judges"}


def clean_judge_names(text: str) -> list[str]:
    """Turn 'CLAY, GILMAN, and KETHLEDGE,' into ['CLAY', 'GILMAN', 'KETHLEDGE'].
    Also copes with 9th-Circuit style: 'Milan D. Smith, Jr., Sandra S. Ikuta, Circuit Judges, and Lawrence L. Piersol,* District Judge'."""
    text = re.sub(r"[∗*†‡§]+", " ", text)                                   # "sitting by designation" footnote markers
    text = re.sub(r",?\s*\b(?:Jr|Sr|II|III|IV)\b\.?", " ", text, flags=re.I)         # generational suffixes are not separate judges
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    text = re.sub(r"\b(?:(?:Senior|Chief|Circuit|District)\s+)*(?:Judges?|Justices?)\b", ",", text, flags=re.I)   # whole title, plural included (no stray 's')
    parts = re.split(r",|\band\b", text, flags=re.I)
    names = []
    for part in parts:
        cleaned = " ".join(w for w in part.strip().split() if w.lower() not in _TITLE_WORDS)
        if cleaned and len(cleaned.split()) <= 3 and (len(re.sub(r"[^A-Za-z]", "", cleaned)) >= 3 or cleaned.upper() == "HO") and re.search(r"[A-Za-z]{2,}", cleaned):
            names.append(cleaned.strip())
    return list(dict.fromkeys(names))


def find_judges(pages: list[str]) -> list[str]:
    """Panel from the 'Before: A, B, and C, Circuit Judges.' line (first three pages)."""
    for text in pages[:3]:
        # end at "Judge(s)." (with the period) so "DIAZ, Chief Judge, and KING and WYNN, Circuit Judges." is read whole
        m = re.search(r"Before:?\s+(.*?)Judges?\s*\.", text, re.S | re.I) or re.search(r"Before:?\s+(.*?)Judges?\b", text, re.S | re.I)
        if m:
            block = re.sub(r"\s+", " ", m.group(1))
            names = clean_judge_names(block)
            if names:
                return names
    return []


# "KETHLEDGE, Circuit Judge, dissenting."  /  "Judge KETHLEDGE, dissenting."  /  "X, J., concurring in part and dissenting in part"
_HEADER_NAME_FIRST = re.compile(
    r"^\s*(?P<name>[A-Z][\w.'’\- ]{1,40}?),?\s*(?:(?:Senior |Chief |Circuit |District )*(?:Judge|J\.)),?\s*"
    r"(?:\(pg\.? \d+\),?\s*)?(?:concurring[^.;]{0,40}?\s+and\s+|dissenting\b\s*)?\(?\s*(?P<kind>dissent(?:ing|s)?(?: in part)?)", re.I)
_JOIN_WRAP = re.compile(r"(\b(?:and|Judge|Judges)|,)[ \t]*\n[ \t]*(?=(?:concurring|dissent))", re.I)
_HEADER_JUDGE_FIRST = re.compile(
    r"^\s*(?:(?:Senior |Chief |Circuit |District )*Judge)\s+(?P<name>[A-Z][\w.'’\-]+(?: [A-Z][\w.'’\-]+)?),?\s*"
    r"(?:concurring[^.;]{0,40}?\s+and\s+)?(?P<kind>dissent(?:ing|s)?(?: in part)?)", re.I)

_IN_PART = re.compile(r"dissent(?:ing|s|ed)?\s+in\s+part|partial(?:ly)?\s+(?:concurrence and partial\s+)?dissent|"
                      r"concurr\w*\s+in\s+part\s+and\s+dissent", re.I)
_DISSENT_WORD = re.compile(r"\bdissent(?:ing|s|ed)?\b", re.I)


_WROTE = re.compile(r"\bJudges?\s+(?P<n1>[A-Z][\w'’\-]+)(?:\s+and\s+(?:Judge\s+)?(?P<n2>[A-Z][\w'’\-]+))?\s+(?:each\s+)?(?:wrote|filed|authored)\s+(?P<k>.*?)"
                    r"(?=\s+and\s+(?:(?:Chief|Senior|Circuit|District)\s+)*Judges?\s|[.;]|$)", re.I)


def wrote_opinions(clause: str):
    """4th-Circuit-style summary: 'Judge Diaz wrote a concurring opinion and Judge Agee wrote a dissenting opinion.'
    -> [('Diaz', 'concur'), ('Agee', 'dissent')]  (kind: dissent | dissent_in_part | concur).  Each judge is judged only by the opinion HE or SHE wrote."""
    out = []
    for m in _WROTE.finditer(clause):
        k = m.group("k")
        if re.search(r"dissent(?:ing|s)?\s+in\s+part|partial(?:ly)?\s+(?:concurrence and partial\s+)?dissent|concurring in part and dissenting", k, re.I):
            kind = "dissent_in_part"
        elif re.search(r"dissent", k, re.I):
            kind = "dissent"
        else:
            kind = "concur"
        for n in (m.group("n1"), m.group("n2")):
            if n:
                out.append((n, kind))
    return out


def _surname_hits(clause: str, judges: list[str]) -> list[str]:
    hits = []
    for j in judges:
        for w in j.split():
            if len(w) > 2 and re.search(r"\b" + re.escape(w) + r"\b", clause, re.I):
                hits.append(j)
                break
    if len(hits) > 1:                                  # two judges share a surname (William / Jill Pryor): the first name decides
        by_full = [j for j in hits if len(j.split()) > 1 and re.search(r"\b" + re.escape(j.split()[0]) + r"\b", clause, re.I)
                   and re.search(r"\b" + re.escape(j.split()[-1]) + r"\b", clause, re.I)]
        if by_full and len(by_full) < len(hits):
            return by_full
    return hits


def _clauses(text: str) -> list[str]:
    out = []
    for line in text.split("\n"):
        for part in re.split(r";|(?<=[a-z]{3})\.\s+(?=[A-Z])", line):
            if part.strip():
                out.append(part.strip())
    return out


# "James L. Dennis, Circuit Judge, joined by Stewart and Graves, Circuit Judges, dissenting:"  (may wrap across lines)
# "Higginson, Circuit Judge, joined by Costa, Circuit Judge, dissenting in part:"   /   "X, Circuit Judge, dissenting, joined by Y"
_HEADER_JOINED = re.compile(
    r"^[ \t]*(?P<author>[A-Z][\w.'’\- ]{1,40}?),\s*(?:(?:Senior |Chief |Circuit |District )*Judge)\s*,?\s*"
    r"(?:(?P<kind0>(?:concurring[^:;]{0,60}?\s+and\s+)?dissenting(?: in part)?)\s*,?\s*)?"
    r"joined\s+(?:in\s+part\s+)?by\s+(?P<joiners>[^:;]{1,200}?)\s*,?\s*(?:(?:Senior |Chief |Circuit |District )*Judges?)\s*,?\s*"
    r"(?P<kind>(?:concurring[^:;]{0,60}?\s+and\s+)?dissenting(?: in part)?)?\s*[:.]?", re.I | re.M)


def _joined_dissents(text: str, judges: list[str]):
    """-> list of (judge names, is_partial) for 'X, joined by Y and Z, ..., dissenting' headers."""
    out = []
    for m in _HEADER_JOINED.finditer(text):
        kind = m.group("kind0") or m.group("kind")
        if not kind:
            continue
        who = _surname_hits(m.group("author"), judges) + _surname_hits(m.group("joiners"), judges)
        out.append((who, "part" in kind.lower()))
    return out


def find_dissenters(pages: list[str], judges: list[str], headers_only: bool = False) -> tuple[list[str], list[str]]:
    """headers_only=True: only trust "NAME, Circuit Judge, dissenting" header lines (use for full opinion text)."""
    full, part = [], []

    def record(name_or_clause_judges, partial):
        for j in name_or_clause_judges:
            (part if partial else full).append(j)

    for pno, text in enumerate(pages):
        text = _JOIN_WRAP.sub(r"\1 ", text)          # "concurring in part and\ndissenting in part." split across lines
        for who, partial in _joined_dissents(text, judges):
            record(who, partial)
        # (a) dissent headers anywhere in the opinion
        for line in text.split("\n"):
            if re.search(r"rehearing|en banc", line, re.I) and not re.search(r"^\s*[A-Z]", line):
                continue
            m = _HEADER_NAME_FIRST.match(line) or _HEADER_JUDGE_FIRST.match(line)
            if m:
                who = _surname_hits(m.group("name"), judges)
                record(who, bool(_IN_PART.search(line)) or "part" in m.group("kind").lower())

        # (b) first-page style summaries: only the judge(s) in the SAME clause as the dissent word
        if pno < 3 and not headers_only:
            for clause in _clauses(text):
                if not _DISSENT_WORD.search(clause) and not re.search(r"partial dissent", clause, re.I):
                    continue
                if re.search(r"\bdissent(?:ing)? from the denial|rehearing", clause, re.I):
                    continue
                if re.search(r"\b\d+\s+(?:F\.\s?\d?d|F\. ?App|S\. ?Ct|U\.S\.)|\bSee\b|\(\d{4}\)|\bin dissent again\b|\b(?:motion|stay)\b.{0,80}\bin dissent|\bpanel\b.{0,80}\bin dissent", clause):
                    continue   # recounting an earlier ruling ("...with Judge Willett in dissent. See X v. Y, 972 F.3d 649")
                if re.search(r"\b(?:the|that|this) dissent\b|dissent (?:argues|contends|would)", clause, re.I):
                    continue
                wo = wrote_opinions(clause)
                if wo:                                      # "Judge Diaz wrote a concurring opinion and Judge Agee wrote a dissenting opinion"
                    for n, kind in wo:
                        if kind != "concur":
                            record(_surname_hits(n, judges), kind == "dissent_in_part")
                    continue
                record(_surname_hits(clause, judges), bool(_IN_PART.search(clause)))

    dedup = lambda xs: list(dict.fromkeys(xs))
    part = dedup(part)
    full = [j for j in dedup(full) if j not in part]  # a judge who dissents "in part" is not a full dissenter
    return full, part


def parse_panel(pages: list[str]) -> tuple[list[str], list[str], list[str]]:
    judges = find_judges(pages)
    full, part = find_dissenters(pages, judges)
    return judges, full, part


def _pages_pypdf(path: str, max_pages: int) -> list[str]:
    import pypdf
    import logging
    logging.getLogger("pypdf").setLevel(logging.ERROR)   # "fontTools is required..." warnings are harmless
    r = pypdf.PdfReader(path)
    return [(r.pages[i].extract_text() or "") for i in range(min(max_pages, len(r.pages)))]


def _pages_pdfplumber(path: str, max_pages: int) -> list[str]:
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        return [(pdf.pages[i].extract_text() or "") for i in range(min(max_pages, len(pdf.pages)))]


def extract_panel_from_pdf(path: str, max_pages: int = 3) -> tuple[list[str], list[str], list[str]]:
    """Read only the first `max_pages` pages (fast: ~80 ms with pypdf, regardless of opinion length).
    Most circuits list the author / dissenter on page 1.  Raise max_pages (e.g. 100) to also catch dissent headers
    that appear only where the dissent begins, at the cost of reading the whole opinion.
    pypdf is used when installed; if it finds no panel, pdfplumber (slower, better layout) is tried."""
    try:
        result = parse_panel(_pages_pypdf(path, max_pages))
        if result[0]:
            return result
    except ImportError:
        pass
    return parse_panel(_pages_pdfplumber(path, max_pages))


_HEADER_CONCUR = re.compile(r"^[ \t]*(?P<name>[A-Z][\w.'’\- ]{1,40}?),\s*(?:(?:Senior |Chief |Circuit |District )*Judge)\s*,?\s*(?:joined by [^:;]{1,120}?,\s*)?"
                            r"(?P<kind>concurring(?: in the (?:judgment|result)| specially)?)\s*[:.]", re.I | re.M)


def concurrence_only_authors(text: str, judges: list[str]) -> list[str]:
    """Panel judges who wrote a plain concurrence ('X, Circuit Judge, concurring in the judgment:') - they agreed with the result,
    so a stray mention of 'dissent' near their name (in the reasoning or the summary) must not make them dissenters."""
    out = []
    for m in _HEADER_CONCUR.finditer(text):
        for j in _surname_hits(m.group("name"), judges):
            if j not in out:
                out.append(j)
    return out

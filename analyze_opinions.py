"""
analyze_opinions.py -- code every opinion in cN/YEAR/opinions/ (PDF or .txt) with NO online service and NO summaries.

    python analyze_opinions.py 6 --years 2022            # reads c6/2022/opinions/*.pdf|*.txt
    python analyze_opinions.py 6 --years 2022 --jobs 4   # PDF text extraction on 4 processes

For each opinion:
  * text      -> extracted once and cached in cN/YEAR/text/<name>.txt (pages separated by form feed); reruns are instant
  * panel     -> "Before: A, B, and C, Circuit Judges."  (opinion_parser.find_judges)
  * dissents  -> first-page style summaries ("KETHLEDGE, J. (pg. 16), delivered a separate dissenting opinion") in the first 3
                 pages  PLUS  "X, Circuit Judge, [joined by Y,] dissenting" headers anywhere in the opinion
  * direction -> opinion_coder.classify_opinion: majority opinion's opening + its "we affirm/reverse/hold" sentences
                 -> case_classifier (+1 liberal, -1 conservative, 0 neither/unclear)

Writes   cN/combined/case_codings.csv, judge_votes.csv, needs_review.tsv, key_cases.tsv, pseudo_summaries.tsv
(same columns as the summary-based project, so `python judge_ranker.py 6` works unchanged).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from case_classifier import vote_direction
from opinion_coder import classify_opinion, pseudo_summary
from opinion_parser import concurrence_only_authors, find_dissenters, find_judges
from summary_analyzer import normalize_judge

BASE_DIR = Path(__file__).resolve().parent
HIGH_SALIENCE = {"guns", "abortion", "lgbtq", "immigration", "religion", "establishment", "voting",
                 "affirmative_action", "death_penalty"}
_ROLE = r"(?:Plaintiffs?|Petitioners?|Appellants?|Appellees?|Defendants?|Respondents?|Intervenors?|Movants?|Claimants?|Libelants?|Relators?)"


SHORT_NAMES = {"HO"}          # real two-letter surnames (5th Cir. Judge James Ho); every other 1-2 letter token is parsing junk


def extract_pages(path: Path) -> list[str]:
    if path.suffix.lower() == ".txt":
        t = path.read_text(encoding="utf-8", errors="replace")
        if "\f" in t:
            return t.split("\f")
        pages, cur = [], ""                      # no page breaks (bulk-extracted text): cut into ~page-sized chunks
        for line in t.split("\n"):
            cur += line + "\n"
            if len(cur) > 3500:
                pages.append(cur); cur = ""
        return pages + [cur] if cur else pages
    import pypdf
    import logging
    logging.getLogger("pypdf").setLevel(logging.ERROR)   # "fontTools is required..." warnings are harmless
    r = pypdf.PdfReader(str(path))
    pages = []
    for p in r.pages:
        try:
            pages.append(p.extract_text() or "")
        except Exception:
            pages.append("")
    return pages


def load_pages(job):
    path, cache = job
    if cache.exists():
        return path, cache.read_text(encoding="utf-8").split("\f")
    pages = extract_pages(path)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("\f".join(pages), encoding="utf-8")
    return path, pages


def _dc_caption(first_page: str):
    """D.C. Circuit slip opinions put the caption in capitals after the docket number:
    'No. 21-1251 HEATING, AIR ... INTERNATIONAL, ET AL., PETITIONERS v. ENVIRONMENTAL PROTECTION AGENCY ..., RESPONDENTS Consolidated with ... On Petitions for Review'."""
    head = re.sub(r"\s+", " ", first_page[:3500])
    if "DISTRICT OF COLUMBIA CIRCUIT" not in head.upper():
        return None
    m = re.search(r"\bNos?\.?\s*\d{2}-\d{3,5}(?:\s*(?:,|&|and)\s*\d{2}-\d{3,5})*\s+(.*?)(?:\s+Consolidated with|\s+On Petitions? for|\s+On Appeals? from|\s+Appeals? from|\s+On Application|\s+On Motion|\s+Petitions? for|\s+Before\b)", head)
    if not m:
        return None
    cap = m.group(1).strip()
    role = r"(?i:plaintiffs?|petitioners?|appellants?|appellees?|defendants?|respondents?|intervenors?|movants?|cross-appell\w+|cross-petitioners?)"
    parts = re.split(rf"\b{role}\b[^v]*?\s+v\.?\s+", cap, maxsplit=1)
    if len(parts) < 2:
        parts = re.split(r"\s+v\.?\s+", cap, maxsplit=1)
    if len(parts) < 2:
        return None
    first = re.sub(r",?\s*ET AL\.?,?\s*$", "", parts[0].strip(" ,"), flags=re.I)
    second = re.split(rf",?\s*\b{role}\b", parts[1])[0].strip(" ,.")
    first, second = " ".join(first.split()[:10]), " ".join(second.split()[:10])
    return f"{first} v {second}" if first and second else None


def _caption_title0(first_page: str, fallback: str) -> str:
    """'GILBERTO PABLO LORENZO, Petitioner, v. WILLIAM P. BARR, Attorney General, Respondent.' -> 'GILBERTO PABLO LORENZO v WILLIAM P. BARR'"""
    m0 = re.search(r"^Caption:\s*(.+)$", first_page[:500], re.M)      # written by bulk_extract.py
    if m0:
        return m0.group(1).strip()
    import unicodedata
    first_page = re.sub("[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", first_page))
    dc = _dc_caption(first_page)
    if dc:
        return dc      # 7th Cir.: non-breaking hyphens ("Plaintiff\u2011Appellee") and ligatures
    t = re.sub(r"[┐│┘└┌─]", " ", first_page)
    t = re.sub(r"_{4,}", " ", t)
    m11 = re.search(r"(?:D\.?C\.? Docket No\.|Agency No\.|BIA No\.|Tax Court No\.|Docket No\.)\s*[\w:\-.,/ ]{4,40}?(?:-[A-Z]{2,5}|\b[A-Z]{2,5}\b)?\s*\n(.*?)(?:Appeal from|On Appeal|On Petition|Petition for|Petitions? for Review|Before\b)", first_page, re.S) if "ELEVENTH CIRCUIT" in first_page[:1500].upper() else None
    if m11:                                                 # 11th Cir.: caption sits after the docket lines and uses "versus", "Plaintiff - Appellee"
        cap = re.sub(r"\s+", " ", re.sub(r"_{4,}", " ", m11.group(1))).strip()
        cap = re.sub(r"\bversus\b|\bvs\.?\b", "v.", cap, flags=re.I)
        cap = re.sub(r"\s+-\s+(?=(?:Appellants?|Appellees?|Respondents?|Petitioners?|Cross|Intervenor))", " ", cap)
        parts = re.split(rf"\b{_ROLE}\b[^v]*?\s+v\.?\s+", cap, maxsplit=1)
        if len(parts) < 2:
            parts = re.split(r"\s+v\.?\s+", cap, maxsplit=1)
        if len(parts) == 2:
            first = " ".join(parts[0].strip(" ,").split()[:10])
            second = " ".join(re.split(rf",?\s*\b{_ROLE}\b", parts[1])[0].strip(" ,.").split()[:10])
            if first and second:
                return f"{first} v {second}"
        head = re.split(rf",?\s*\b{_ROLE}\b", cap)[0].strip(" ,.:")
        if head and re.match(r"(?i)in re\b", head):
            return " ".join(head.split()[:12])
    end = r"(?:\bNo\.|\bOn (?:Appeal|Petition)|\bAppeal from|\bPetition for)"
    m = (re.search(r"for the \w+(?: \w+)? circuit\s+(.*?)" + end, t, re.S | re.I)
         or re.search(r"Circuit\s+(.*?)" + end, t, re.S))
    if m and not m.group(1).strip():                     # 7th Cir.: "Circuit ____ No. 17-1142 RICHARD WATKINS, Plaintiff-Appellee, v. ... Appeal from"
        m = re.search(r"Circuit\s+(.*?)(?:\bOn (?:Appeal|Petition)|\bAppeal from|\bPetition for)", t, re.S)
    if not m:
        return fallback
    cap = re.sub(r"\s+", " ", m.group(1)).strip()
    cap = re.sub(r"^Nos?\.\s*(?:\d{2}-\d{3,5}\s*(?:,|&|and)?\s*)+", "", cap)          # drop the docket numbers that open the caption block
    parts = re.split(rf"\b{_ROLE}\b[^v]*?\s+v\.?\s+", cap, maxsplit=1)
    if len(parts) < 2:
        parts = re.split(r"\s+v\.?\s+", cap, maxsplit=1)
    if len(parts) < 2:
        head = re.split(rf",?\s*\b{_ROLE}\b", cap)[0].strip(" ,.:")          # "IN RE: JOHN SMITH, Petitioner"
        return " ".join(head.split()[:12]) if head and re.match(r"(?i)in re\b", head) else fallback
    first = parts[0].strip(" ,")
    second = re.split(rf",?\s*\b{_ROLE}\b", parts[1])[0].strip(" ,.")
    first, second = " ".join(first.split()[:10]), " ".join(second.split()[:10])
    return f"{first} v {second}" if first and second else fallback


def _block_caption(first_page: str):
    """5th / 10th Cir. layouts: 'IN THE UNITED STATES COURT OF APPEALS FOR THE FIFTH CIRCUIT No. 17-40078 UNITED STATES OF AMERICA, Plaintiff - Appellee, v. MARIA ALVAREZ, Defendant - Appellant. Appeal from ...'
    and '... TENTH CIRCUIT GILBERT POSTELLE, Petitioner - Appellant, No. 16-6290v. MIKE CARPENTER*, Interim Warden, ..., Respondent - Appellee. APPEAL FROM ...'"""
    import unicodedata
    t = re.sub("[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", first_page[:4000]))
    m = re.search(r"(.*?)(?:\bAPPEAL FROM\b|\bAppeal from\b|\bON APPEAL\b|\bOn Appeal\b|\bON PETITION\b|\bOn Petition\b|\bPetitions? for Review\b|\bBefore\b)", t, re.S)
    if not m:
        return None
    blk = m.group(1)
    ms = list(re.finditer(r"CIRCUIT\b|Circuit\b", blk))
    if not ms:
        return None
    cap = blk[ms[-1].end():]
    cap = re.sub(r"\b(?:UNPUBLISHED|PUBLISH|FILED)\b", " ", cap)
    cap = re.sub(r"\bNos?\.\s*[\w-]+(?:\s*(?:,|&|and)\s*[\w-]+)*?(?=\s*v\b|\s|$)", " ", cap)
    cap = re.sub(r"\s+", " ", cap).strip()
    parts = re.split(rf"\b{_ROLE}\b[^v]*?\s+v\.?\s+", cap, maxsplit=1)
    if len(parts) < 2:
        parts = re.split(r"\s+v\.?\s+", cap, maxsplit=1)
    if len(parts) < 2:
        return None
    first = re.split(rf",?\s*\b{_ROLE}\b", parts[0])[0].strip(" ,*")
    second = re.split(rf",?\s*\b{_ROLE}\b", parts[1])[0].strip(" ,.*")
    second = re.sub(r"\*", "", second).split(",")[0].strip()                 # "MIKE CARPENTER, Interim Warden, ..." -> the named party
    first, second = " ".join(first.split()[:10]), " ".join(second.split()[:10])
    return f"{first} v {second}" if first and second else None


def caption_roles(first_page: str) -> str:
    """'Plaintiff - Appellee ... Defendant - Appellant' from the caption block -> a one-line 'Caption roles: ...' sentence the classifier uses to learn who appealed (and so who won below)."""
    import unicodedata
    t = re.sub("[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", first_page[:4000]))
    m = re.search(r"(.*?)(?:\bAPPEAL FROM\b|\bAppeal from\b|\bON APPEAL\b|\bOn Appeal\b|\bON PETITION\b|\bOn Petition\b|\bBefore\b|\bOpinion\b)", t, re.S)
    blk = m.group(1) if m else t[:1500]
    roles = re.findall(r"\b(Plaintiffs?|Petitioners?|Defendants?|Respondents?|Intervenors?|Movants?|Claimants?|Counter-?claimants?|Third-?Party (?:Plaintiffs?|Defendants?))\s*-\s*(Appellants?|Appellees?|Cross-?Appellants?|Cross-?Appellees?)\b", blk, re.I)
    if not roles:
        return ""
    return "Caption roles: " + "; ".join(f"{a}-{b}" for a, b in dict.fromkeys(roles)) + "."


def caption_title(first_page: str, fallback: str) -> str:
    r = _caption_title0(first_page, fallback)
    if r == fallback:
        r = _block_caption(first_page) or fallback
    return r


_VARIANT = re.compile(r"^(ca\d+_\d{6,}[\w\-]*?)\.(?:op\d*|ord|order|opn?|\d+|reh|amd|rev|sub|corr)$", re.I)


def case_base(stem: str) -> str:
    """11th Cir. files like ca11_202011622.op / .op2 / .ord / .1 are re-issues, orders or rehearing steps of the SAME case as ca11_202011622."""
    m = _VARIANT.match(stem)
    return m.group(1) if m else stem


def dedupe_variants(entries):
    """entries: [(year, path)] -> one entry per case.  The plain '<case>.pdf' wins; otherwise the longest file (the real opinion, not an order)."""
    groups = {}
    for y, p in entries:
        groups.setdefault(case_base(p.stem), []).append((y, p))
    keep, dropped = [], 0
    for base, items in groups.items():
        plain = [it for it in items if it[1].stem == base]
        pick = plain[0] if plain else max(items, key=lambda it: it[1].stat().st_size if it[1].exists() else 0)
        keep.append(pick)
        dropped += len(items) - 1
    return sorted(keep, key=lambda it: (it[0], it[1].name)), dropped


def analyze_one(path: Path, pages: list[str], year: int, max_panel: int):
    full = "\n".join(pages)
    judges = find_judges(pages[:3])
    dis, part = find_dissenters(pages[:3], judges) if path.suffix.lower() == ".pdf" else ([], [])
    d2, p2 = find_dissenters(pages, judges, headers_only=True)
    dis = list(dict.fromkeys(dis + d2))
    part = list(dict.fromkeys(part + p2))
    real = {j for j in (d2 + p2)}                                       # judges with a genuine "..., dissenting" header
    only_concur = [j for j in concurrence_only_authors(full, judges) if j not in real]
    dis = [j for j in dis if j not in only_concur]                       # wrote a concurrence: agreed with the result
    part = [j for j in part if j not in only_concur]
    judges = [j for j in judges if len(normalize_judge(j)) >= 3 or normalize_judge(j) in SHORT_NAMES]         # drop footnote/garbage tokens
    part_keys = {normalize_judge(j) for j in part}
    dis_keys = {normalize_judge(j) for j in dis} - part_keys
    title = caption_title(pages[0][:3500] if pages else "", path.stem)
    docket = (re.search(r"No\.\s*(\d{2}-\d{3,5})", pages[0] if pages else "") or [None, ""])[1]
    contested = bool(dis_keys or part_keys)
    roles = caption_roles(pages[0][:3500] if pages else "")
    coding = classify_opinion((roles + " " + full) if roles else full, title, contested=contested)
    case_row = {
        "filename": path.name, "year": year, "title": title, "docket": docket, "issue": coding.issue,
        "secondary_issue": coding.secondary_issue or "", "direction": coding.direction, "confidence": coding.confidence,
        "weight": coding.weight, "claim_succeeded": "" if coding.claim_succeeded is None else int(coding.claim_succeeded),
        "disposition": coding.disposition, "contested": int(contested), "dissent_source": "opinion_text",
        "needs_review": int(coding.needs_review or (coding.direction != 0 and coding.confidence < 0.4)),
        "reason": coding.reason, "backend": coding.backend, "panel_size": len(judges), "pages": len(pages),
        "judges": ";".join(judges), "dissenters": ";".join(sorted(dis_keys)), "dissenters_in_part": ";".join(sorted(part_keys))}
    votes = []
    if 2 <= len(judges) <= max_panel:
        for j in judges:
            key = normalize_judge(j)
            role = "dissent" if key in dis_keys else "dissent_in_part" if key in part_keys else "majority"
            votes.append({"judge": key, "judge_as_scraped": j, "filename": path.name, "year": year, "issue": coding.issue,
                          "majority_direction": coding.direction, "role": role,
                          "vote": vote_direction(coding.direction, role if role != "dissent_in_part" else "in_part"),
                          "weight": coding.weight, "confidence": coding.confidence, "contested": int(contested)})
    return case_row, votes, {"filename": path.name, "title": title, "pseudo_summary": ((roles + " ") if roles else "") + pseudo_summary(full)}


def write_table(path: Path, rows, delim=","):
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=delim)
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("court", help="circuit number, e.g. 6")
    ap.add_argument("--years", default="auto", help="2022, 2019-2023 or auto")
    ap.add_argument("--max-panel", type=int, default=5)
    ap.add_argument("--jobs", type=int, default=1, help="processes for PDF text extraction")
    args = ap.parse_args()

    court = "c" + args.court
    if args.years == "auto":
        years = sorted(int(p.name) for p in (BASE_DIR / court).glob("[12][0-9][0-9][0-9]") if (p / "opinions").is_dir())
    else:
        a, _, b = args.years.partition("-")
        years = list(range(int(a), int(b or a) + 1))

    cases, votes, pseudo = [], [], []
    seen_text, dup_texts = set(), 0
    every = []
    for year in years:
        folder = BASE_DIR / court / str(year) / "opinions"
        every += [(year, p) for p in sorted(folder.glob("*")) if p.suffix.lower() in {".pdf", ".txt"}] if folder.is_dir() else []
    every, dropped = dedupe_variants(every)
    if dropped:
        print(f"{dropped} re-issued/order/rehearing variants (.op2, .ord, .1 ...) folded into their base case")
    for year in years:
        files = [p for y, p in every if y == year]
        folder = BASE_DIR / court / str(year) / "opinions"
        print(f"[{year}] {len(files)} opinions in {folder}")
        jobs = [(p, BASE_DIR / court / str(year) / "text" / (p.stem + ".txt")) for p in files]
        if args.jobs > 1:
            with ProcessPoolExecutor(args.jobs) as ex:
                loaded = list(ex.map(load_pages, jobs, chunksize=8))
        else:
            loaded = map(load_pages, jobs)
        for path, pages in loaded:
            if not any(p.strip() for p in pages):
                print(f"  NO TEXT (scanned PDF?): {path.name}")
                continue
            fp = hashlib.md5(re.sub(r"\W+", "", "".join(pages)).lower().encode("utf-8", "ignore")).hexdigest()
            if fp in seen_text:       # consolidated appeals: the same opinion is filed under several docket numbers; count it once
                dup_texts += 1
                continue
            seen_text.add(fp)
            c, v, ps = analyze_one(path, pages, year, args.max_panel)
            cases.append(c); votes.extend(v); pseudo.append(ps)

    if dup_texts:
        print(f"{dup_texts} identical copies of consolidated-appeal opinions (same text under several docket numbers) counted once")
    out = BASE_DIR / court / "combined"
    out.mkdir(parents=True, exist_ok=True)
    write_table(out / "case_codings.csv", cases)
    write_table(out / "judge_votes.csv", votes)
    write_table(out / "needs_review.tsv", [c for c in cases if c["needs_review"]], "\t")
    write_table(out / "key_cases.tsv", [c for c in cases if c["issue"] in HIGH_SALIENCE], "\t")
    write_table(out / "pseudo_summaries.tsv", pseudo, "\t")
    coded = sum(1 for c in cases if c["direction"] != 0)
    contested = sum(c["contested"] for c in cases)
    nopanel = sum(1 for c in cases if c["panel_size"] < 2)
    print(f"\n{len(cases)} opinions: {coded} coded liberal/conservative, {len(cases) - coded} neither/unclear, "
          f"{contested} with a dissent, {nopanel} with no panel parsed")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()

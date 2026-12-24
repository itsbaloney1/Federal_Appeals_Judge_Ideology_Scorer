"""
summary_analyzer.py -- code every scraped summary and turn it into per-judge votes.

    python summary_analyzer.py 11                         # eleventh circuit, years 2019-2023, rule-based coder
    python summary_analyzer.py 9 --years 2021-2023
    python summary_analyzer.py 4 --backend llm            # needs `pip install anthropic` + ANTHROPIC_API_KEY

Reads   <court>/<year>/summaries/*.txt           (written by opinion_scraper.py, same format as before)
Writes  <court>/combined/case_codings.csv        one row per case: issue, direction, confidence, reason ...
        <court>/combined/judge_votes.csv         one row per (judge, case): role + signed vote
        <court>/combined/needs_review.tsv        low-confidence / mixed cases to eyeball
        <court>/combined/key_cases.tsv           cases on the high-salience issues (like your old key_cases.txt)

Convention: +1 = liberal outcome, -1 = conservative outcome, 0 = neither / not coded.
The majority gets the case direction; a dissenter gets the opposite; a partial dissenter gets 0.

This replaces the old summary_analyzer.py / summary_analyzer_only_dissenters.py, make_upper.py and
record_amalgamter.py: judge-name cleanup now happens here (normalize_judge) and everything lands in
one tidy table, so there are no per-year, per-judge CSVs to merge.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from pathlib import Path

from case_classifier import classify_case, vote_direction

BASE_DIR = Path(__file__).resolve().parent
HIGH_SALIENCE = {"guns", "abortion", "lgbtq", "immigration", "religion", "establishment", "voting",
                 "affirmative_action", "death_penalty"}
_SUFFIX = {"JR", "SR", "II", "III", "IV"}


def parse_file(path: Path) -> dict:
    """Same file format the scraper writes, parsed by section header instead of splitting on '==='."""
    content = path.read_text(encoding="utf-8")
    pieces = re.split(r"^=== (.+?) ===\s*$", content, flags=re.M)
    sections = {"Summary": "", "Judges": [], "Dissenters": [], "Dissenters In Part": []}
    for header, body in zip(pieces[1::2], pieces[2::2]):
        body = body.strip()
        if header == "Summary":
            sections["Summary"] = body
        elif header in sections:
            lines = [ln.strip() for ln in body.split("\n") if ln.strip()]
            sections[header] = [] if (not lines or body.lower() == "none") else lines
    return sections


_SAME_SURNAME = [   # (surname, regex on the full name as scraped, key) - judges who share a surname on the same court
    ("SMITH", r"\brandy\b|\bN\.?\s*R\.?\s", "NRSMITH"), ("SMITH", r"\bmilan\b|^\s*M\.?\s", "MSMITH"),
    ("FLETCHER", r"\bbetty\b|^\s*B\.?\s", "BFLETCHER"), ("FLETCHER", r"\bwilliam\b|^\s*W\.?\s", "WFLETCHER"),
    ("PRYOR", r"\bjill\b|\bj\.?\s*l\.?\s", "JPRYOR"), ("PRYOR", r"\bwilliam\b|\bw\.?\s*h\.?\s", "WPRYOR"),
    ("SMITH", r"\blavenski\b|\bl\.?\s*r\.?\s", "LSMITH"), ("SMITH", r"\bjustin\b|\bj\.?\s*p\.?\s", "JUSTINSMITH"),      # 8th Cir.
    ("KELLY", r"\bjane\b|\bj\.?\s*l\.?\s", "JANEKELLY"), ("KELLY", r"\bjohn\b|\bj\.?\s*r\.?\s|\bj\.?\s*d\.?\s", "JOHNKELLY"),   # 8th Cir.
]


def normalize_judge(name: str) -> str:
    """'Pamela Harris', 'HARRIS', 'Judge Harris,' -> 'HARRIS'  (surname, upper-case; same key make_upper used).
    Judges who share a surname on one court keep an initial: 'N. Randy Smith' -> NRSMITH, 'Milan D. Smith' -> MSMITH."""
    base = _normalize_plain(name)
    for sur, rx, key in _SAME_SURNAME:
        if base == sur and re.search(rx, re.sub(r"[;,]", " ", name), re.I):
            return key
    return base


def _normalize_plain(name: str) -> str:
    name = re.sub(r"[;,]", " ", name.replace(" ", " "))
    words = [w.strip(".") for w in name.split() if w.strip(".")]
    words = [w for w in words if w.upper() not in _SUFFIX and w.lower() not in {"judge", "justice", "chief", "circuit", "senior"}]
    if not words:
        return ""
    last = words[-1]
    if len(words) >= 2 and words[-2].lower() in {"van", "von", "de", "del", "della", "di", "da", "la", "le", "st"}:
        last = words[-2] + last                    # "Lawrence Van Dyke" -> VANDYKE (not DYKE)
    return "".join(c for c in last.upper() if unicodedata.category(c).startswith("L") or c in "-'")


def get_classifier(backend: str):
    if backend == "llm":
        from llm_backend import classify_case_llm
        return classify_case_llm
    return classify_case


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("court", help="circuit number, e.g. 11")
    ap.add_argument("--years", default="auto", help="e.g. 2019-2023, 2021, or 'auto' = every year folder found")
    ap.add_argument("--max-panel", type=int, default=5,
                    help="cases listing more judges than this (en banc) are coded but produce no per-judge votes")
    ap.add_argument("--backend", choices=["rules", "llm"], default="rules")
    ap.add_argument("--review-below", type=float, default=0.4, help="confidence under which a case is listed for review")
    args = ap.parse_args()

    court = "c" + args.court
    if args.years == "auto":
        years = sorted(int(p.name) for p in (BASE_DIR / court).glob("[12][0-9][0-9][0-9]") if (p / "summaries").is_dir())
    else:
        a, _, b = args.years.partition("-")
        years = range(int(a), int(b or a) + 1)
    classify = get_classifier(args.backend)
    cl_path = BASE_DIR / court / "dissents_courtlistener.json"   # written by courtlistener_dissents.py
    try:
        cl = {k: v for k, v in json.loads(cl_path.read_text(encoding="utf-8")).items() if v.get("status") == "ok"}
    except Exception:
        cl = {}
    if cl:
        print(f"using CourtListener dissent data for {len(cl)} cases")

    out_dir = BASE_DIR / court / "combined"
    out_dir.mkdir(parents=True, exist_ok=True)
    case_rows, vote_rows = [], []

    for year in years:
        folder = BASE_DIR / court / str(year) / "summaries"
        if not folder.is_dir():
            print(f"[{year}] no summaries folder, skipping")
            continue
        files = sorted(folder.glob("*.txt"))
        print(f"[{year}] {len(files)} summaries")
        for path in files:
            data = parse_file(path)
            if not data["Summary"].strip():
                print(f"  EMPTY SUMMARY: {path.name}")
                continue

            coding = classify(data["Summary"], title=path.stem)
            judges = data["Judges"]
            dis = {normalize_judge(j) for j in data["Dissenters"]}
            part = {normalize_judge(j) for j in data["Dissenters In Part"]}
            source = "summary_file"
            if path.name in cl:   # CourtListener result replaces the (undercounted) scraped lists
                dis = {normalize_judge(j) for j in cl[path.name].get("dissenters", [])}
                part = {normalize_judge(j) for j in cl[path.name].get("in_part", [])}
                source = "courtlistener_" + cl[path.name].get("source", "")
            contested = bool(dis or part)

            case_rows.append({
                "filename": path.name, "year": year, "issue": coding.issue, "secondary_issue": coding.secondary_issue or "",
                "direction": coding.direction, "confidence": coding.confidence, "weight": coding.weight,
                "claim_succeeded": "" if coding.claim_succeeded is None else int(coding.claim_succeeded),
                "disposition": coding.disposition, "contested": int(contested), "dissent_source": source,
                "needs_review": int(coding.needs_review or (coding.direction != 0 and coding.confidence < args.review_below)),
                "reason": coding.reason, "backend": coding.backend})

            en_banc_ok = path.name in cl and len(judges) <= 17   # dissent list verified from the full opinion text
            if (len(judges) > args.max_panel and not en_banc_ok) or len(judges) < 2:
                continue  # en banc (whole court listed) or panel not parsed: cannot say who joined the majority
            for j in judges:
                key = normalize_judge(j)
                if not key:
                    continue
                role = "dissent" if key in dis else "dissent_in_part" if key in part else "majority"
                vote_rows.append({
                    "judge": key, "judge_as_scraped": j, "filename": path.name, "year": year, "issue": coding.issue,
                    "majority_direction": coding.direction, "role": role,
                    "vote": vote_direction(coding.direction, role if role != "dissent_in_part" else "in_part"),
                    "weight": coding.weight, "confidence": coding.confidence, "contested": int(contested)})

    def write(name, rows, delim=","):
        if not rows:
            return
        with open(out_dir / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=delim)
            w.writeheader()
            w.writerows(rows)

    write("case_codings.csv", case_rows)
    write("judge_votes.csv", vote_rows)
    write("needs_review.tsv", [r for r in case_rows if r["needs_review"]], "\t")
    write("key_cases.tsv", [r for r in case_rows if r["issue"] in HIGH_SALIENCE], "\t")

    n = len(case_rows)
    coded = sum(1 for r in case_rows if r["direction"] != 0)
    print(f"\n{n} cases: {coded} coded liberal/conservative, {n - coded} neither/unclear, "
          f"{sum(r['needs_review'] for r in case_rows)} flagged for review")
    print(f"Wrote {out_dir}")


if __name__ == "__main__":
    main()

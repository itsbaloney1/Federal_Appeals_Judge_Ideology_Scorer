"""
explain_case.py -- show WHY a case got its label: the pseudo-summary the classifier saw, the issue scores (with the exact words that
triggered each pattern), and the fate notes.   Use it on any row you think is wrong, then send me the output.

    python explain_case.py 6 2022 "Bates"            # any part of the file name (matches cN/YEAR/text/*.txt or opinions/*)
    python explain_case.py 6 2022 20a0134p --chars 3000
"""
import argparse
import sys
from pathlib import Path

import case_classifier as cc
import opinion_coder as oc

BASE = Path(__file__).resolve().parent


def explain(text: str, title: str = "", chars: int = 2500, out=print):
    ps = oc.pseudo_summary(text)
    full = f"{title}. {ps}" if title else ps
    out(f"=== PSEUDO-SUMMARY ({len(ps)} chars; first/last {chars // 2}) ===")
    out(ps if len(ps) <= chars else ps[: chars // 2] + "\n  [...]\n" + ps[-chars // 2:])
    out("\n=== ISSUE SCORES (raw score after adjustments; patterns that matched) ===")
    for iid, raw in cc.score_issues(full)[:5]:
        hits = []
        for rx, w in cc.ISSUES[iid].patterns:
            m = rx.search(full)
            if m:
                hits.append(f"{m.group(0)[:30]!r}(+{w})")
        out(f"  {iid:<16} {raw:>5.1f}   " + ", ".join(hits[:8]))
    r = cc.classify_case(ps, title)
    out("\n=== RESULT ===")
    out(f"  issue={r.issue}  direction={r.direction:+d}  conf={r.confidence}  disposition={r.disposition}  needs_review={r.needs_review}")
    out(f"  reason: {r.reason}")
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("court")
    ap.add_argument("year")
    ap.add_argument("name", help="part of the file name")
    ap.add_argument("--chars", type=int, default=2500)
    a = ap.parse_args()
    folder = BASE / f"c{a.court}" / a.year
    files = [p for sub in ("text", "opinions") for p in sorted((folder / sub).glob("*")) if a.name.lower() in p.name.lower() and p.suffix == ".txt"]
    if not files:
        raise SystemExit(f"no cached text matching {a.name!r} in {folder / 'text'} (run analyze_opinions.py first)")
    p = files[0]
    print("file:", p)
    from analyze_opinions import caption_title
    t = p.read_text(encoding="utf-8", errors="replace")
    explain(t, caption_title(t[:4000], p.stem), a.chars)


if __name__ == "__main__":
    main()

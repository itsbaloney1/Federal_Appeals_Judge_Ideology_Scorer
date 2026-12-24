"""
judge_votes_list.py -- list every coded vote behind one judge's score, with the case title, so the votes can be eyeballed.

    python judge_votes_list.py 5 KING
    python judge_votes_list.py 5 KING --all        # include non-contested cases and vote == 0

Reads cN/combined/judge_votes.csv + case_codings.csv.  vote +1 = liberal side, -1 = conservative side.
Wrong ones are easiest to spot by sorting on 'role': a dissent flips the majority's direction.
"""
import argparse
import csv
from pathlib import Path

BASE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("court")
    ap.add_argument("judge")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    d = BASE / f"c{a.court}" / "combined"
    cases = {r["filename"]: r for r in csv.DictReader(open(d / "case_codings.csv", encoding="utf-8-sig"))}
    n = 0
    tot = 0
    print(f"{'vote':>4} {'role':15} {'maj':>3} {'issue':14} {'year':4}  title")
    for r in csv.DictReader(open(d / "judge_votes.csv", encoding="utf-8-sig")):
        if r["judge"].upper() != a.judge.upper():
            continue
        if not a.all and (r["contested"] not in ("1", "True") or int(r["majority_direction"]) == 0 or r["role"] == "dissent_in_part"):
            continue
        c = cases.get(r["filename"], {})
        print(f"{int(r['vote']):>+4} {r['role']:15} {int(r['majority_direction']):>+3} {r['issue'][:14]:14} {r['year']:4}  {c.get('title', r['filename'])[:80]}")
        n += 1
        tot += int(r["vote"])
    print(f"\n{n} votes, sum {tot:+d}")


if __name__ == "__main__":
    main()

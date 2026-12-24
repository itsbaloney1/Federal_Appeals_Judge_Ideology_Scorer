"""
score_labels.py -- who is right more often where the two methods disagree?

    python score_labels.py 6 2019-2023

Reads c6/combined/disagreements_<years>.tsv after you filled the `human_dir` column (+1 = liberal outcome, -1 = conservative,
0 = neither / not an ideological case) for some rows.  Rows left blank are ignored.  Label from the court's actual ruling
(read the summary / opinion), without looking at which method said what, if you can.
"""
import csv
import sys
from math import comb
from pathlib import Path

court, years = sys.argv[1], sys.argv[2]
path = Path(__file__).resolve().parent / f"c{court}" / "combined" / f"disagreements_{years}.tsv"
rows = [r for r in csv.DictReader(open(path, encoding="utf-8"), delimiter="\t") if r["human_dir"].strip() != ""]
if not rows:
    raise SystemExit(f"no labelled rows in {path} (fill the human_dir column first)")
old_ok = new_ok = both = neither = 0
for r in rows:
    h = int(float(r["human_dir"]))
    o, n = int(float(r["old_dir"])), int(float(r["new_dir"]))
    old_ok += o == h and n != h; new_ok += n == h and o != h
    both += o == h and n == h; neither += o != h and n != h
print(f"{len(rows)} labelled disagreements")
print(f"  only OLD right: {old_ok}   only NEW right: {new_ok}   neither right: {neither}   (both right: {both})")
k, n_ = old_ok + new_ok, old_ok + new_ok
if n_:
    p = min(1.0, 2 * sum(comb(n_, i) for i in range(0, min(old_ok, new_ok) + 1)) / 2 ** n_)
    lead = "NEW" if new_ok > old_ok else "OLD" if old_ok > new_ok else "neither"
    print(f"  leader: {lead};  two-sided sign-test p = {p:.3f}  (p > 0.05 means the difference could be chance at this sample size)")
by_kind = {}
for r in rows:
    h = int(float(r["human_dir"])); o, n = int(float(r["old_dir"])), int(float(r["new_dir"]))
    kind = "opposite" if o * n == -1 else "old coded/new neither" if n == 0 else "new coded/old neither"
    d = by_kind.setdefault(kind, [0, 0, 0]); d[0] += 1; d[1] += o == h; d[2] += n == h
print("\nby kind:  n / old right / new right")
for k, v in by_kind.items():
    print(f"  {k:24} {v[0]} / {v[1]} / {v[2]}")

iss = [r for r in rows if r.get("human_issue", "").strip()]
if iss:
    oi = sum(r["old_issue"] == r["human_issue"].strip() for r in iss)
    ni = sum(r["new_issue"] == r["human_issue"].strip() for r in iss)
    print(f"\nissue label (where you gave `human_issue`): {len(iss)} rows -> old right {oi}, new right {ni}")

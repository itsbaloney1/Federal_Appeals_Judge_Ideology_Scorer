"""
compare_rankings.py -- compare two judge rankings (old summary-based vs new opinion-based) side by side.

    python compare_rankings.py 6 --old-project C:\\path\\to\\old_project [--min-votes 5]

Inputs : <old-project>/c6/combined/judge_scores.csv   and   c6/combined/judge_scores.csv   (both from judge_ranker.py)
         appointing_party.csv  (court,judge,party D/R/?,president,note) -- MY recollection of who appointed each judge; please
         check it, add rows for other circuits, and use '?' to leave a judge out.
Prints : side-by-side table + metrics, writes c6/combined/ranking_comparison.csv

Metrics (there is no ground truth for "true ideology", so these are validity checks, not proof):
  * party AUC  -- chance that a random Democratic appointee scores more liberal than a random Republican appointee
                  (1.0 = perfect separation, 0.5 = no signal).  Appointing party is a crude proxy: real judges cross the line.
  * mean gap   -- average score of D appointees minus R appointees.
  * sign errors-- D appointees scoring conservative and R appointees scoring liberal (vs the circuit's own tilt).
  * Spearman   -- rank agreement of the two methods on the judges both rank.
Everything is also computed on the COMMON set (judges with >= --min-votes coded votes under BOTH methods) so neither method is
rewarded for ranking a different, easier set of judges.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    r = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def spearman(a, b):
    if len(a) < 3:
        return float("nan")
    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return num / den if den else float("nan")


def auc(scores_d, scores_r):
    if not scores_d or not scores_r:
        return float("nan")
    wins = sum((d > r) + 0.5 * (d == r) for d in scores_d for r in scores_r)
    return wins / (len(scores_d) * len(scores_r))


def party_metrics(scores: dict, party: dict):
    d = [v for j, v in scores.items() if party.get(j) == "D"]
    r = [v for j, v in scores.items() if party.get(j) == "R"]
    return {"n_D": len(d), "n_R": len(r), "auc": auc(d, r),
            "gap": (sum(d) / len(d) - sum(r) / len(r)) if d and r else float("nan"),
            "D_wrong_side": sum(v < 0 for v in d), "R_wrong_side": sum(v > 0 for v in r)}


def load_scores(path: Path):
    out = {}
    for r in csv.DictReader(open(path, encoding="utf-8")):
        if r.get("sign"):          # newer ranker files are conservative = +; this script works with liberal = +
            for k in ("lean", "raw_lean", "vs_court", "peer_lean", "peer_vs_court"):
                if r.get(k) not in (None, ""):
                    r[k] = str(-float(r[k]))
        out[r["judge"]] = r
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("court")
    ap.add_argument("--old-project", required=True)
    ap.add_argument("--min-votes", type=int, default=5)
    ap.add_argument("--party-file", default=str(BASE_DIR / "appointing_party.csv"))
    ap.add_argument("--score", choices=["vs_court", "lean"], default="vs_court")
    args = ap.parse_args()

    old = load_scores(Path(args.old_project) / f"c{args.court}" / "combined" / "judge_scores.csv")
    new = load_scores(BASE_DIR / f"c{args.court}" / "combined" / "judge_scores.csv")
    party = {r["judge"].upper(): r["party"] for r in csv.DictReader(open(args.party_file, encoding="utf-8"))
             if r["court"] == args.court and r["party"] in ("D", "R")}
    sc = args.score
    o_s = {j: float(r[sc]) for j, r in old.items() if int(r["coded_votes"]) >= args.min_votes}
    n_s = {j: float(r[sc]) for j, r in new.items() if int(r["coded_votes"]) >= args.min_votes}
    common = sorted(set(o_s) & set(n_s))
    o_rank = {j: i + 1 for i, j in enumerate(sorted(o_s, key=lambda j: -o_s[j]))}
    n_rank = {j: i + 1 for i, j in enumerate(sorted(n_s, key=lambda j: -n_s[j]))}

    rows = []
    for j in sorted(set(o_s) | set(n_s), key=lambda j: -(n_s.get(j, o_s.get(j)))):
        rows.append({"judge": j, "party": party.get(j, "?"), "old_score": o_s.get(j, ""), "new_score": n_s.get(j, ""),
                     "old_rank": o_rank.get(j, ""), "new_rank": n_rank.get(j, ""),
                     "old_votes": old[j]["coded_votes"] if j in old else "", "new_votes": new[j]["coded_votes"] if j in new else ""})
    print(f"{sc} (+ liberal, - conservative); judges with >= {args.min_votes} coded votes\n")
    print(f"{'judge':14}{'party':>6}{'old':>8}{'new':>8}{'old#':>6}{'new#':>6}{'old votes':>11}{'new votes':>11}")
    for r in rows:
        f = lambda v: f"{v:+.2f}" if v != "" else "   -"
        print(f"{r['judge']:14}{r['party']:>6}{f(r['old_score']):>8}{f(r['new_score']):>8}{r['old_rank']:>6}{r['new_rank']:>6}"
              f"{r['old_votes']:>11}{r['new_votes']:>11}")
    with open(BASE_DIR / f"c{args.court}" / "combined" / "ranking_comparison.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)

    print(f"\njudges ranked: old {len(o_s)}, new {len(n_s)}, both {len(common)}")
    print(f"total coded votes: old {sum(int(r['coded_votes']) for r in old.values())}, new {sum(int(r['coded_votes']) for r in new.values())}")
    print(f"Spearman between methods (common judges): {spearman([o_s[j] for j in common], [n_s[j] for j in common]):.2f}")
    print("\nParty validity (D vs R appointees; higher AUC/gap = better):")
    for label, o_sub, n_sub in (("all judges each method ranks", o_s, n_s),
                                ("common judges only", {j: o_s[j] for j in common}, {j: n_s[j] for j in common})):
        mo, mn = party_metrics(o_sub, party), party_metrics(n_sub, party)
        print(f"  [{label}]")
        for name, m in (("old", mo), ("new", mn)):
            print(f"    {name}: AUC {m['auc']:.2f}  gap {m['gap']:+.2f}  (D n={m['n_D']}, R n={m['n_R']})  "
                  f"D scoring conservative: {m['D_wrong_side']}, R scoring liberal: {m['R_wrong_side']}")
    print(f"\nwrote {BASE_DIR / f'c{args.court}' / 'combined' / 'ranking_comparison.csv'}")
    unknown = sorted(j for j in set(o_s) | set(n_s) if j not in party)
    if unknown:
        print(f"no party on file (add to appointing_party.csv to include them): {', '.join(unknown)}")


if __name__ == "__main__":
    main()

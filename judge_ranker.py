"""
judge_ranker.py -- turn judge_votes.csv into a liberal <-> conservative score per judge.

    python judge_ranker.py 11
    python judge_ranker.py 11 --min-votes 5 --include-unanimous 0.25

Score ("lean") for a judge:

        lean = sum(vote * weight * confidence)  /  (sum(weight * confidence) + K)

 * vote        +1 voted for the liberal outcome, -1 for the conservative one (dissenters are flipped,
               partial dissents and not-coded cases contribute nothing)
 * weight      salient issues (guns, abortion, LGBTQ, ...) count more; routine criminal appeals and
               procedural rulings (standing, jurisdiction, time bars) count less
 * confidence  how sure the coder was about the case
 * K           shrinkage toward 0, so a judge with two lopsided votes does not top the table.

lean is in [-1, +1] as WRITTEN OUT: +1 = always on the conservative side of contested cases, -1 = always liberal (votes are
coded +1 liberal internally and the sign is flipped when printing/writing; the 'sign' column marks files in this convention).
Only CONTESTED cases (at least one dissent) count by default, because a unanimous panel says little
about any one judge; use --include-unanimous 0.25 to let them count a quarter as much.

peer_lean (extra column): the same score, but every vote is reweighted by who else was on the panel.
    mult = clamp(1 + peer_strength * vote * mean_lean_of_the_other_judges)
A liberal vote beside two very conservative colleagues counts for less (the judge is only more liberal than them);
a conservative vote beside them counts for more (even more conservative than other conservatives); the mirror image
holds on a liberal panel.  Colleagues' leans are the plain (shrunk) leans from the first pass; the voter's own lean is
never part of the average (only the other judges on the panel count).  One pass only.  Tune with --peer-strength (0 = same as lean).

This replaces the old topic-list scoring, which assigned each topic one fixed direction no matter
who was asking for what.
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("court")
    ap.add_argument("--min-votes", type=int, default=3, help="hide judges with fewer coded votes than this")
    ap.add_argument("--min-confidence", type=float, default=0.4, help="ignore cases coded with less confidence than this")
    ap.add_argument("--shrink", type=float, default=2.0, help="K: pseudo-weight pulling scores toward 0")
    ap.add_argument("--include-unanimous", type=float, default=0.0, metavar="W",
                    help="weight multiplier for non-contested cases (default 0 = ignore them)")
    ap.add_argument("--peer-strength", type=float, default=1.0, help="how strongly the other judges' leans reweight a vote (0 = off; default 1 -> multiplier 0..2)")
    args = ap.parse_args()

    folder = BASE_DIR / ("c" + args.court) / "combined"
    path = folder / "judge_votes.csv"
    if not path.exists():
        raise SystemExit(f"{path} not found - run summary_analyzer.py {args.court} first")

    recs = []          # (case, judge, vote, weight*conf*mult)
    num, den = defaultdict(float), defaultdict(float)
    n_votes, issue_num, issue_den, issue_n = defaultdict(int), defaultdict(float), defaultdict(float), defaultdict(int)
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            vote, conf, w = int(r["vote"]), float(r["confidence"]), float(r["weight"])
            if int(r["majority_direction"]) == 0 or r["role"] == "dissent_in_part" or conf < args.min_confidence:
                continue
            mult = 1.0 if int(r["contested"]) else args.include_unanimous
            if mult == 0:
                continue
            ww = w * conf * mult
            j = r["judge"]
            recs.append((r["filename"], j, vote, ww))
            num[j] += vote * ww
            den[j] += ww
            n_votes[j] += 1
            k = (j, r["issue"])
            issue_num[k] += vote * ww
            issue_den[k] += ww
            issue_n[k] += 1

    # ---- peer-adjusted lean: reweight each vote by the lean of the other judges on that panel (leave-this-case-out)
    def peer_scores():
        """One pass: each vote is reweighted by the mean plain lean of the OTHER judges on that panel (never the voter's own)."""
        lean = {j: num[j] / (den[j] + args.shrink) for j in num}
        panels = defaultdict(list)
        for c, j, v, ww in recs:
            panels[c].append(j)
        pn, pd = defaultdict(float), defaultdict(float)
        for c, j, v, ww in recs:
            others = [lean[j2] for j2 in panels[c] if j2 != j]
            m = sum(others) / len(others) if others else 0.0
            mult = min(2.0, max(0.1, 1 + args.peer_strength * v * m))
            pn[j] += v * ww * mult
            pd[j] += ww * mult
        return pn, pd
    pnum, pden = peer_scores() if args.peer_strength else (num, den)
    peer_mean = sum(pnum.values()) / max(sum(pden.values()), 1e-9)

    court_mean = sum(num.values()) / max(sum(den.values()), 1e-9)   # the circuit's overall tilt (mostly pro-government outcomes)
    rows = []
    for j in num:
        if n_votes[j] < args.min_votes:
            continue
        rows.append({"judge": j, "lean": round(num[j] / (den[j] + args.shrink), 3),
                     "raw_lean": round(num[j] / den[j], 3) if den[j] else 0.0,
                     "vs_court": round(num[j] / (den[j] + args.shrink) - court_mean, 3),
                     "coded_votes": n_votes[j], "effective_weight": round(den[j], 2),
                     "peer_lean": round(pnum[j] / (pden[j] + args.shrink), 3),
                     "peer_vs_court": round(pnum[j] / (pden[j] + args.shrink) - peer_mean, 3)})
    # Display / file convention: CONSERVATIVE = +, LIBERAL = -.  (Internally the votes are +1 liberal; only the numbers written out are flipped.)
    for r in rows:
        for k in ("lean", "raw_lean", "vs_court", "peer_lean", "peer_vs_court"):
            r[k] = round(-r[k], 3) + 0.0
        r["sign"] = "conservative+"
    rows.sort(key=lambda r: -r["vs_court"])

    print(f"Judge lean (+ = conservative, - = liberal), circuit {args.court}, "
          f"{'contested cases only' if not args.include_unanimous else 'contested + unanimous x' + str(args.include_unanimous)}\n")
    print(f"circuit-wide tilt: {-court_mean:+.2f}  (vs_court = judge's lean minus this; sorted by it)\n")
    print(f"{'judge':22} {'vs_court':>9} {'lean':>7} {'raw':>7} {'votes':>6} {'peer_lean':>10}")
    for r in rows:
        print(f"{r['judge']:22} {r['vs_court']:>+9.2f} {r['lean']:>+7.2f} {r['raw_lean']:>+7.2f} {r['coded_votes']:>6} {r['peer_lean']:>+10.2f}")

    with open(folder / "judge_scores.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["judge", "lean", "raw_lean", "vs_court", "coded_votes", "effective_weight", "peer_lean", "peer_vs_court", "sign"])
        w.writeheader()
        w.writerows(rows)
    with open(folder / "judge_issue_breakdown.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["judge", "issue", "lean", "coded_votes"])
        for (j, issue), n in sorted(issue_n.items()):
            if n_votes[j] >= args.min_votes:
                w.writerow([j, issue, round(-issue_num[(j, issue)] / issue_den[(j, issue)], 3) + 0.0 if issue_den[(j, issue)] else 0, n])
    print(f"\nWrote {folder / 'judge_scores.csv'} and judge_issue_breakdown.csv")


if __name__ == "__main__":
    main()

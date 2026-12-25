"""
topic_correlation.py -- how well does a judge's lean on ONE topic track their lean on everything ELSE?

    python topic_correlation.py                          # every c*/combined/judge_issue_breakdown.csv found next to this script
    python topic_correlation.py 5 9 11                   # only those circuits
    python topic_correlation.py --files a.csv b.csv      # explicit judge_issue_breakdown.csv files (one court per file)
    python topic_correlation.py --min-topic-votes 3 --min-other-votes 8 --min-judges 15
    python topic_correlation.py --within-court           # subtract each court's own mean first (removes circuit tilt)
    python topic_correlation.py --csv out.csv            # also save the table

For every topic T the script builds, per judge:
    topic_lean  = the judge's lean on T                       (from judge_issue_breakdown.csv)
    other_lean  = the judge's vote-weighted lean on ALL OTHER topics   (T itself is left out, so the topic is never correlated with itself)
and reports the Pearson correlation between the two across judges, a Spearman rank correlation, and a 95% confidence interval.

Reading it: a high r (say 0.6+) means the topic behaves like the judge's general ideology; a low r means that topic is its own thing
(or too noisy).  Topic scores built from 1-3 votes are noisy, which pulls every r down -- raise --min-topic-votes to see the effect.

Inclusion rules (so tiny samples do not produce fake numbers)
  * a judge enters a topic only with >= --min-topic-votes coded votes on it AND >= --min-other-votes on the other topics
  * a topic is reported only if >= --min-judges judges qualify (default 15); the rest are listed as skipped
The breakdown file does not carry per-vote confidence, so leans are averaged with the coded-vote counts as weights (an approximation of the
weight x confidence used in judge_scores.csv).  Signs: the files use conservative = +; correlations do not depend on the sign.
"""
from __future__ import annotations

import argparse
import csv
import math
import statistics as st
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def load_breakdown(path):
    """-> {judge: {issue: (lean, votes)}}"""
    out = defaultdict(dict)
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                out[r["judge"].strip().upper()][r["issue"]] = (float(r["lean"]), int(r["coded_votes"]))
            except (KeyError, ValueError):
                continue
    return out


def ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    rk = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            rk[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return rk


def pearson(x, y):
    if len(x) < 3 or len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return st.correlation(x, y)


def fisher_ci(r, n):
    if r is None or n < 4 or abs(r) >= 1:
        return None, None
    z, se = math.atanh(r), 1 / math.sqrt(n - 3)
    return math.tanh(z - 1.96 * se), math.tanh(z + 1.96 * se)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("courts", nargs="*", help="circuit numbers / 'dc' (default: all with a judge_issue_breakdown.csv)")
    ap.add_argument("--files", nargs="+", help="judge_issue_breakdown.csv files to use instead of the c*/combined folders")
    ap.add_argument("--min-topic-votes", type=int, default=3, help="min coded votes a judge needs on the topic (default 3)")
    ap.add_argument("--min-other-votes", type=int, default=8, help="min coded votes a judge needs on all other topics (default 8)")
    ap.add_argument("--min-judges", type=int, default=15, help="min judges needed to report a topic (default 15)")
    ap.add_argument("--within-court", action="store_true", help="subtract each court's mean topic/other lean before correlating (removes circuit tilt)")
    ap.add_argument("--csv", help="also write the table to this CSV")
    args = ap.parse_args()

    sources = []          # (court label, path)
    if args.files:
        sources = [(Path(p).stem if len(args.files) == 1 else f"file{i + 1}", Path(p)) for i, p in enumerate(args.files)]
    else:
        wanted = {c.lower().lstrip("c") for c in args.courts}
        for d in sorted(BASE_DIR.glob("c*/combined")):
            name = d.parent.name[1:]
            if (not wanted or name.lower() in wanted) and (d / "judge_issue_breakdown.csv").exists():
                sources.append((name, d / "judge_issue_breakdown.csv"))
    if not sources:
        raise SystemExit("no judge_issue_breakdown.csv files found (run judge_ranker.py first, or pass --files)")

    # (court, judge) -> {issue: (lean, votes)}
    data = {}
    for court, path in sources:
        for judge, issues in load_breakdown(path).items():
            data[(court, judge)] = issues
    topics = sorted({i for v in data.values() for i in v})

    rows, skipped = [], []
    for topic in topics:
        pts = []           # (court, topic_lean, other_lean, topic_votes, other_votes)
        for (court, judge), issues in data.items():
            if topic not in issues:
                continue
            tl, tn = issues[topic]
            on = sum(n for i, (l, n) in issues.items() if i != topic)
            if tn < args.min_topic_votes or on < args.min_other_votes:
                continue
            ol = sum(l * n for i, (l, n) in issues.items() if i != topic) / on
            pts.append((court, tl, ol, tn, on))
        if len(pts) < args.min_judges:
            skipped.append((topic, len(pts)))
            continue
        if args.within_court:
            by = defaultdict(list)
            for p in pts:
                by[p[0]].append(p)
            adj = []
            for c, ps in by.items():
                mt, mo = st.mean(p[1] for p in ps), st.mean(p[2] for p in ps)
                adj += [(c, p[1] - mt, p[2] - mo, p[3], p[4]) for p in ps]
            pts = adj
        x, y = [p[2] for p in pts], [p[1] for p in pts]       # x = other topics, y = this topic
        r = pearson(x, y)
        rho = pearson(ranks(x), ranks(y))
        lo, hi = fisher_ci(r, len(pts))
        rows.append({"topic": topic, "judges": len(pts), "total_topic_votes": sum(p[3] for p in pts),
                     "pearson_r": round(r, 3) if r is not None else "", "ci95_low": round(lo, 3) if lo is not None else "",
                     "ci95_high": round(hi, 3) if hi is not None else "", "spearman": round(rho, 3) if rho is not None else "",
                     "mean_topic_lean": round(st.mean(y), 3) if not args.within_court else "",
                     "mean_other_lean": round(st.mean(x), 3) if not args.within_court else ""})
    rows.sort(key=lambda r: -(r["pearson_r"] if r["pearson_r"] != "" else -9))

    mode = "within-court (circuit mean removed)" if args.within_court else "pooled across courts"
    print(f"Topic lean vs. lean on all other topics -- {len(data)} judge-court records from {len(sources)} file(s); {mode}")
    print(f"a judge counts for a topic with >= {args.min_topic_votes} votes on it and >= {args.min_other_votes} elsewhere; "
          f"topics need >= {args.min_judges} judges\n")
    print(f"{'topic':16} {'judges':>6} {'topic votes':>11} {'pearson':>8} {'95% CI':>16} {'spearman':>9}")
    for r in rows:
        ci = f"[{r['ci95_low']:+.2f}, {r['ci95_high']:+.2f}]" if r["ci95_low"] != "" else "n/a"
        p = f"{r['pearson_r']:+.2f}" if r["pearson_r"] != "" else "n/a"
        s = f"{r['spearman']:+.2f}" if r["spearman"] != "" else "n/a"
        print(f"{r['topic']:16} {r['judges']:>6} {r['total_topic_votes']:>11} {p:>8} {ci:>16} {s:>9}")
    if skipped:
        print("\nskipped (too few qualifying judges): " + ", ".join(f"{t} ({n})" for t, n in sorted(skipped, key=lambda s: -s[1])))
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["topic"])
            w.writeheader()
            w.writerows(rows)
        print(f"\nwrote {args.csv}")


if __name__ == "__main__":
    main()

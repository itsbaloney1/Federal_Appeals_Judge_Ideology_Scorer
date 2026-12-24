"""
president_stats.py -- mean / median / standard deviation of judge scores, grouped by appointing president.

    python president_stats.py                    # every court with combined/judge_scores.csv
    python president_stats.py 5 9 11             # only these circuits
    python president_stats.py --min-votes 10     # ignore judges with fewer coded votes (default 5)
    python president_stats.py --csv out.csv      # also save the table

Metrics (columns of judge_scores.csv): raw_lean (unshrunk), lean (shrunk toward 0), peer_lean (reweighted by who else sat on each panel).
Each judge counts once, whatever the court.  A judge listed in several courts is counted per court.  Presidents come from appointing_party.csv
(the same file visualize_judges.py uses); judges with no row, or no president, are skipped and reported.  Scores are shown with conservative = +, liberal = - (older judge_scores.csv files without a 'sign' column are flipped on load).  Std dev is the sample std dev (blank for n=1).
"""
from __future__ import annotations

import argparse
import csv
import statistics as st
from pathlib import Path

from visualize_judges import BASE_DIR, load_parties, load_scores, president_key

METRICS = ["raw_lean", "lean", "peer_lean"]
ORDER = ["kennedy", "johnson", "nixon", "ford", "carter", "reagan", "bush41", "clinton", "bush43", "obama", "trump", "biden"]


def collect(scores, parties, courts=None, min_votes=5):
    """{(president key, label): {metric: [values]}}, skipped judges"""
    groups, skipped = {}, []
    for court, rows in scores.items():
        if courts and court not in courts:
            continue
        for r in rows:
            if r["votes"] < min_votes:
                continue
            party, pres = parties.get((court, r["judge"].upper()), ("", ""))
            key, label, _ = president_key(pres, party)
            if not pres.strip() or key in ("dem", "rep") or label.lower().startswith("unknown"):
                skipped.append((court, r["judge"]))
                continue
            g = groups.setdefault((key, label), {m: [] for m in METRICS})
            for m in METRICS:
                if m in r:
                    g[m].append(r[m])
    return groups, skipped


def summarize(groups):
    rows = []
    for (key, label), g in sorted(groups.items(), key=lambda kv: ORDER.index(kv[0][0]) if kv[0][0] in ORDER else 99):
        for m in METRICS:
            v = g[m]
            if not v:
                continue
            rows.append({"president": label, "metric": m, "n": len(v), "mean": round(st.mean(v), 3), "median": round(st.median(v), 3),
                         "stdev": round(st.stdev(v), 3) if len(v) > 1 else ""})
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("courts", nargs="*")
    ap.add_argument("--min-votes", type=int, default=5)
    ap.add_argument("--party-file", default=str(BASE_DIR / "appointing_party.csv"))
    ap.add_argument("--base-dir", default=str(BASE_DIR))
    ap.add_argument("--csv")
    a = ap.parse_args()
    scores = load_scores(a.base_dir)
    if not scores:
        raise SystemExit("no c*/combined/judge_scores.csv found -- run judge_ranker.py first")
    groups, skipped = collect(scores, load_parties(a.party_file), set(a.courts) or None, a.min_votes)
    rows = summarize(groups)
    for m in METRICS:
        print(f"\n== {m} ==\n{'president':<22}{'n':>4}{'mean':>9}{'median':>9}{'stdev':>9}")
        for r in rows:
            if r["metric"] == m:
                sd = f"{r['stdev']:>9.3f}" if r["stdev"] != "" else f"{'-':>9}"
                print(f"{r['president']:<22}{r['n']:>4}{r['mean']:>+9.3f}{r['median']:>+9.3f}{sd}")
    if skipped:
        print(f"\n(skipped {len(skipped)} judges with no president listed, e.g. {', '.join(f'{c}:{j}' for c, j in skipped[:5])})")
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["president", "metric", "n", "mean", "median", "stdev"])
            w.writeheader()
            w.writerows(rows)
        print(f"wrote {a.csv}")


if __name__ == "__main__":
    main()

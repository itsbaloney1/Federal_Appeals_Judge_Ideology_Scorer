"""
visualize_judges.py -- plot judge_ranker.py's scores, coloured by the appointing president.

    python visualize_judges.py                       # every c*/combined/judge_scores.csv  ->  one plot per circuit + a super plot
    python visualize_judges.py 6 9 11                # only these circuits
    python visualize_judges.py --metric raw_lean     # lean (default, shrunk toward 0) | raw_lean (unshrunk) | vs_court (lean minus the circuit's tilt) | peer_lean | peer_vs_court (reweighted by who else sat on each panel)
    python visualize_judges.py --labels all          # name every dot on the super plot (default: the most extreme few per end)
    python visualize_judges.py --show                # also open the windows

Colours: Democratic appointees in blues/purples (Kennedy/Johnson teal -> Carter navy -> Clinton blue -> Obama indigo -> Biden purple), Republican appointees in
reds/oranges (Nixon dark red -> Ford -> Reagan red -> Bush 41 red-orange -> Bush 43 orange -> Trump amber).  Unknown appointer = grey.
Axis: right = liberal side of contested cases (+), left = conservative (-).  Dot size grows with the number of coded votes.
Output: c<N>/combined/judge_plot_<metric>.png for each circuit and judge_super_plot_<metric>.png next to this script.
Party/president come from appointing_party.csv (court,judge,party,president,note); several rows are from memory ("verify").
"""
from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# (key, label, colour) in chronological order within each party
PRESIDENTS = [      # each party keeps its hue (blue / red); the more recent the president, the darker the shade
    ("kennedy", "Kennedy (D)", "#bfdbfe"), ("johnson", "Johnson (D)", "#93c5fd"), ("carter", "Carter (D)", "#60a5fa"),
    ("clinton", "Clinton (D)", "#3b82f6"), ("obama", "Obama (D)", "#1d4ed8"), ("biden", "Biden (D)", "#1e3a8a"),
    ("nixon", "Nixon (R)", "#fca5a5"), ("ford", "Ford (R)", "#f87171"), ("reagan", "Reagan (R)", "#ef4444"),
    ("bush41", "G.H.W. Bush (R)", "#dc2626"), ("bush43", "G.W. Bush (R)", "#b91c1c"), ("trump", "Trump (R)", "#7f1d1d"),
]
_COLOR = {k: c for k, _, c in PRESIDENTS}
_LABEL = {k: l for k, l, _ in PRESIDENTS}
_PARTY_FALLBACK = {"D": ("dem", "Democratic (president unknown)", "#3b6fd4"), "R": ("rep", "Republican (president unknown)", "#d9352a")}
UNKNOWN = ("unknown", "Unknown appointer", "#9ca3af")


def president_key(president: str, party: str = ""):
    """Normalise the free-text president column -> (key, label, colour)."""
    p = (president or "").lower()
    p = re.split(r"[/(]\s*recess|/", p)[0] if ("/" in p or "recess" in p) else p      # 'Clinton (recess) / Bush', 'Reagan/Trump' -> the first one named
    for key in ("kennedy", "johnson", "carter", "clinton", "obama", "biden", "nixon", "ford", "reagan", "trump"):
        if key in p:
            return key, _LABEL[key], _COLOR[key]
    if "bush" in p:
        if re.search(r"h\.?\s?w|g\.?h\.?w|41|senior|sr", p) and not re.search(r"g\.?w\.?\s*bush|bush\s*\(g\.?w", p):
            return "bush41", _LABEL["bush41"], _COLOR["bush41"]
        if re.search(r"g\.?\s?w\.?\s*bush|bush\s*\(g\.?\s?w|43|junior|jr", p):
            return "bush43", _LABEL["bush43"], _COLOR["bush43"]
    return _PARTY_FALLBACK.get((party or "").upper(), UNKNOWN)


def load_parties(path):
    """(court, JUDGE) -> (party, president)"""
    out = {}
    if Path(path).exists():
        for r in csv.DictReader(open(path, encoding="utf-8")):
            out[(r["court"].strip(), r["judge"].strip().upper())] = (r["party"].strip(), r["president"].strip())
    return out


def load_scores(base_dir):
    """{court: [row dicts]} for every c*/combined/judge_scores.csv under base_dir (sorted numerically)."""
    out = {}
    for p in sorted(Path(base_dir).glob("c*/combined/judge_scores.csv"), key=lambda q: _court_sort(q.parent.parent.name[1:])):
        court = p.parent.parent.name[1:]
        rows = []
        for r in csv.DictReader(open(p, encoding="utf-8")):
            try:
                k = 1.0 if r.get("sign") else -1.0          # files without a 'sign' column are from the older ranker (liberal = +): flip to conservative = +
                rows.append({"judge": r["judge"], "lean": k * float(r["lean"]), "raw_lean": k * float(r["raw_lean"]), "vs_court": k * float(r["vs_court"]),
                             "votes": int(float(r["coded_votes"]))})
                for extra in ("peer_lean", "peer_vs_court"):          # only in files written by the newer judge_ranker.py
                    if r.get(extra) not in (None, ""):
                        rows[-1][extra] = k * float(r[extra])
            except (KeyError, ValueError):
                continue
        if rows:
            out[court] = rows
    return out


def _court_sort(c):
    return (0, int(c), "") if c.isdigit() else (1, 0, c)


def points(scores, parties, metric, courts=None):
    pts = []
    for court, rows in scores.items():
        if courts and court not in courts:
            continue
        for r in rows:
            if metric not in r:
                continue
            party, pres = parties.get((court, r["judge"].upper()), ("", ""))
            key, label, color = president_key(pres, party)
            pts.append({"court": court, "judge": r["judge"], "score": r[metric],
                         "votes": r["votes"], "key": key, "label": label, "color": color, "party": party})
    return pts


def _legend(ax, pts, loc="upper left"):
    from matplotlib.lines import Line2D
    seen = {}
    for p in pts:
        seen.setdefault(p["label"], p["color"])
    order = [l for _, l, _ in PRESIDENTS if l in seen] + [l for l in seen if l not in {x for _, x, _ in PRESIDENTS}]
    handles = [Line2D([0], [0], marker="o", ls="", color=seen[l], markersize=8, label=l) for l in order]
    if handles:
        ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.01, 1.0), fontsize=8, frameon=False, title="appointed by")


def _size(v):
    return 30 + 7 * min(v, 40)


_METRIC_TITLE = {"lean": "lean (shrunk toward 0)", "raw_lean": "raw lean (unshrunk)", "vs_court": "lean relative to the circuit's tilt",
                 "peer_lean": "peer-adjusted lean (votes reweighted by the other judges on each panel)",
                 "peer_vs_court": "peer-adjusted lean relative to the circuit's tilt"}


def plot_court(court, pts, metric, out_path, show=False):
    import matplotlib
    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    pts = sorted(pts, key=lambda p: p["score"])
    n = len(pts)
    fig, ax = plt.subplots(figsize=(10.5, max(3.2, 0.32 * n + 1.6)))
    ys = range(n)
    ax.axvline(0, color="#6b7280", lw=1)
    for y, p in zip(ys, pts):
        ax.hlines(y, 0, p["score"], color=p["color"], alpha=0.35, lw=2)
    ax.scatter([p["score"] for p in pts], list(ys), s=[_size(p["votes"]) for p in pts], c=[p["color"] for p in pts], edgecolors="white", linewidths=0.8, zorder=3)
    ax.set_yticks(list(ys))
    ax.set_yticklabels([f"{p['judge']} ({p['votes']})" for p in pts], fontsize=8)
    lim = max(0.15, max(abs(p["score"]) for p in pts) * 1.15)
    ax.set_xlim(-lim, lim)
    ax.set_xlabel(f"\u2190 liberal            {_METRIC_TITLE[metric]} (conservative = +)            conservative \u2192")
    ax.set_title(f"Circuit {court}: judge lean, coloured by appointing president   (n = coded contested votes)")
    ax.grid(axis="x", alpha=0.25)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    _legend(ax, pts)
    fig.tight_layout()
    fig.savefig(out_path, dpi=160)
    if show:
        plt.show()
    plt.close(fig)
    return out_path


def _stack(pts, width):
    """1-D 'beeswarm': dots that would overlap on the line are stacked above/below it."""
    placed, ys = [], []
    for p in sorted(range(len(pts)), key=lambda i: pts[i]["score"]):
        x = pts[p]["score"]
        k = 0
        while True:
            y = ((k + 1) // 2) * (1 if k % 2 else -1)
            if all(abs(x - px) > width or y != py for px, py in placed):
                break
            k += 1
        placed.append((x, y)); ys.append((p, y))
    out = [0] * len(pts)
    for i, y in ys:
        out[i] = y
    return out


def plot_super(pts, metric, out_path, labels="extremes", show=False, courts_label=""):
    import matplotlib
    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(15, 6.2 if labels == "all" else 5.2))
    lim = max(0.15, max(abs(p["score"]) for p in pts) * 1.1)
    ys = _stack(pts, width=lim * 0.012)
    ax.axhline(0, color="#374151", lw=1.2, zorder=1)
    ax.axvline(0, color="#9ca3af", lw=0.8, ls="--", zorder=1)
    ax.scatter([p["score"] for p in pts], ys, s=[_size(p["votes"]) * 0.6 for p in pts], c=[p["color"] for p in pts], edgecolors="white", linewidths=0.6, zorder=3, alpha=0.95)
    order = sorted(range(len(pts)), key=lambda i: pts[i]["score"])
    pick = order if labels == "all" else (order[:6] + order[-6:] if labels == "extremes" else [])
    top = max([abs(y) for y in ys] + [1])
    step = 1.3 if labels != "all" else 3.6
    for rank, i in enumerate(pick):
        p, y = pts[i], ys[i]
        up = 1 if rank % 2 == 0 else -1                     # alternate above / below the stack, in 3 staggered tiers
        tier = (rank // 2) % 3
        ty = up * (top + 1.2 + tier * step)
        ax.annotate(f"{p['court']}:{p['judge']}", (p["score"], y), xytext=(p["score"], ty), textcoords="data", ha="center", va="bottom" if up > 0 else "top",
                    fontsize=6.5 if labels == "all" else 8, rotation=90 if labels == "all" else 0, color="#111827",
                    arrowprops=dict(arrowstyle="-", color="#9ca3af", lw=0.5, shrinkA=0, shrinkB=2))
    reach = top + 1.2 + 2 * step + (5 if labels == "all" else 1.5) if pick else top + 2
    ax.set_xlim(-lim, lim)
    ax.set_ylim(-reach, reach)
    ax.set_yticks([])
    ax.set_xlabel(f"\u2190 liberal            {_METRIC_TITLE[metric]} (conservative = +)            conservative \u2192")
    ax.set_title(f"All judges{courts_label}: {len(pts)} judges, coloured by appointing president (dot size = coded votes; stacked where they overlap)")
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    _legend(ax, pts, "upper left")
    fig.tight_layout()
    fig.savefig(out_path, dpi=160)
    if show:
        plt.show()
    plt.close(fig)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("courts", nargs="*", help="circuit numbers to include (default: every c* folder that has combined/judge_scores.csv)")
    ap.add_argument("--metric", choices=["lean", "raw_lean", "vs_court", "peer_lean", "peer_vs_court"], default="lean",
                    help="peer_lean / peer_vs_court need judge_scores.csv from the newer judge_ranker.py (re-run it first)")
    ap.add_argument("--labels", choices=["extremes", "all", "none"], default="extremes", help="which dots get names on the super plot")
    ap.add_argument("--party-file", default=str(BASE_DIR / "appointing_party.csv"))
    ap.add_argument("--base-dir", default=str(BASE_DIR))
    ap.add_argument("--no-per-court", action="store_true", help="only the super plot")
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()
    base = Path(a.base_dir)
    scores = load_scores(base)
    if a.courts:
        scores = {c: r for c, r in scores.items() if c in a.courts}
    if not scores:
        raise SystemExit(f"no c*/combined/judge_scores.csv found under {base} (run judge_ranker.py <court> first)")
    if a.metric.startswith("peer_") and not any(a.metric in r for rows in scores.values() for r in rows):
        raise SystemExit(f"{a.metric} is not in any judge_scores.csv - re-run judge_ranker.py <court> with the new version first")
    parties = load_parties(a.party_file)
    allpts = []
    for court, _rows in scores.items():
        pts = points({court: _rows}, parties, a.metric)
        allpts += pts
        unknown = sum(p["key"] == "unknown" for p in pts)
        if not a.no_per_court:
            out = plot_court(court, pts, a.metric, base / f"c{court}" / "combined" / f"judge_plot_{a.metric}.png", a.show)
            print(f"circuit {court}: {len(pts)} judges ({unknown} with no appointer in appointing_party.csv) -> {out}")
    out = plot_super(allpts, a.metric, base / f"judge_super_plot_{a.metric}.png", a.labels, a.show, courts_label=f" (circuits {', '.join(scores)})")
    print(f"super plot ({len(allpts)} judges) -> {out}")
    missing = sorted({(p["court"], p["judge"]) for p in allpts if p["key"] == "unknown"})
    if missing:
        print("no appointer found for:", ", ".join(f"{c}:{j}" for c, j in missing[:40]) + (" ..." if len(missing) > 40 else ""))


if __name__ == "__main__":
    main()

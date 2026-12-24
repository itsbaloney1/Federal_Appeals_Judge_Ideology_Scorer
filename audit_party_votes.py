"""Find decisions where an R-appointed judge voted liberal, or a D-appointed judge voted conservative, and write
one CSV with everything needed to judge whether the case was coded wrongly.

Usage:
    python audit_party_votes.py 9                       # reads c9/combined/
    python audit_party_votes.py 9 --strict              # only the most suspicious rows
    python audit_party_votes.py 6 --dir some/other/dir  # folder with case_codings.csv, judge_votes.csv, pseudo_summaries.*
Output: c<N>/combined/party_audit_c<N>.csv  (upload this to Claude)

Rules
  * "cross vote" = R judge with vote +1 (liberal) or D judge with vote -1 (conservative). Votes already include dissents
    (a dissenter votes against the majority direction).
  * Only CONTESTED cases (at least one dissent) are listed unless --all-cases is given.
  * Skipped: cases where some party has judges on BOTH sides (R vs R, D vs D split), and judges whose party is unknown ('?').
  * `pattern` is "all_R_liberal" / "all_D_conservative" when every known-party majority judge crossed (the most suspicious),
    otherwise "partial".  Sorted most suspicious first.
  * RANK CROSSES (needs judge_scores.csv from judge_ranker.py): the --top-k (default 2) most liberal judges voting conservative, and
    the --top-k most conservative judges voting liberal, among judges with >= --min-votes coded votes (default 10).  These are
    flagged even when the party rule skips the case (e.g. a 2-1 split inside one party).  `rank_cross` names them.
  * Fill `correct_direction` (+1 / -1 / 0) and `notes` if you like; Claude can use them directly.
"""
import argparse, csv, sys
from pathlib import Path

csv.field_size_limit(10**9)
BASE = Path(__file__).resolve().parent


def load_parties(path, court):
    """court+surname -> 'D'/'R'.  Judges are identified by surname only in the opinion data, so when two judges of one court share a surname
    and have DIFFERENT parties on file the name is ambiguous: it is dropped (ignored in the audit) instead of silently taking the last row."""
    out, clash = {}, set()
    for r in csv.DictReader(open(path, encoding="utf-8")):
        if r["court"].strip() == str(court) and r["party"].strip() in ("D", "R"):
            k, v = r["judge"].strip().upper(), r["party"].strip()
            if k in out and out[k] != v:
                clash.add(k)
            out[k] = v
    for k in clash:
        out.pop(k, None)
    if clash:
        print("ambiguous surnames (different parties on file, ignored):", ", ".join(sorted(clash)))
    return out


def load_pseudo(d):
    p = d / "pseudo_summaries.tsv"
    if p.exists():
        return {r["filename"]: r["pseudo_summary"] for r in csv.DictReader(open(p, encoding="utf-8"), delimiter="\t")}
    p = d / "pseudo_summaries.csv"            # headerless: filename, title, text
    if p.exists():
        return {r[0]: r[2] for r in csv.reader(open(p, encoding="utf-8")) if len(r) >= 3}
    return {}


def top_judges(path, k, min_votes):
    """-> (set of the k most liberal, set of the k most conservative) judge names (upper-case) by vs_court among judges with enough coded votes.
    A judge is only a 'top liberal' if vs_court > 0 and only a 'top conservative' if vs_court < 0, so a short list can never name one judge as both.
    If fewer than 2*k judges reach min_votes, the threshold is relaxed (down to 5) and a note is printed."""
    if not k or not Path(path).exists():
        return set(), set()
    allrows = list(csv.DictReader(open(path, encoding="utf-8")))
    for r in allrows:
        if r.get("sign"):          # newer ranker files are conservative = +; this check works with liberal = +
            r["vs_court"] = str(-float(r["vs_court"]))
    mv = min_votes
    while mv > 5 and sum(int(float(r["coded_votes"])) >= mv for r in allrows) < 2 * k:
        mv -= 1
    if mv != min_votes:
        print(f"note: only judges with >= {mv} coded votes are ranked for the top-judge check (too few reach {min_votes})")
    rows = [r for r in allrows if int(float(r["coded_votes"])) >= mv]
    rows.sort(key=lambda r: -float(r["vs_court"]))
    lib = {r["judge"].upper() for r in rows[:k] if float(r["vs_court"]) > 0}
    con = {r["judge"].upper() for r in rows[-k:] if float(r["vs_court"]) < 0}
    return lib, con


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("court")
    ap.add_argument("--dir"); ap.add_argument("--party-file", default=str(BASE / "appointing_party.csv"))
    ap.add_argument("--out"); ap.add_argument("--all-cases", action="store_true", help="include uncontested (unanimous) cases; default is contested only")
    ap.add_argument("--strict", action="store_true", help="only all_R_liberal / all_D_conservative rows")
    ap.add_argument("--years", help="e.g. 2019-2023")
    ap.add_argument("--top-k", type=int, default=2, help="how many of the most liberal / most conservative judges to watch (0 = off)")
    ap.add_argument("--min-votes", type=int, default=10, help="a judge needs this many coded votes to count as a top judge")
    a = ap.parse_args(argv)
    d = Path(a.dir) if a.dir else BASE / f"c{a.court}" / "combined"
    parties = load_parties(a.party_file, a.court)
    cases = {r["filename"]: r for r in csv.DictReader(open(d / "case_codings.csv", encoding="utf-8"))}
    pseudo = load_pseudo(d)
    votes = {}
    for r in csv.DictReader(open(d / "judge_votes.csv", encoding="utf-8")):
        votes.setdefault(r["filename"], []).append(r)
    top_lib, top_con = top_judges(d / "judge_scores.csv", a.top_k, a.min_votes)
    if a.top_k and not (top_lib or top_con):
        print("note: no judge_scores.csv (run judge_ranker.py first) -- rank crosses skipped")
    lo, hi = (map(int, a.years.split("-")) if a.years else (0, 9999))

    rows = []
    for fn, vs in votes.items():
        c = cases.get(fn)
        if not c or (not a.all_cases and str(c.get("contested","")).strip() not in ("1","True","true")) or not (lo <= int(c["year"] or 0) <= hi):
            continue
        side = {"maj": [], "dis": []}
        for v in vs:
            p = parties.get(v["judge"].upper())
            if p and v["role"] in ("majority", "dissent"):
                side["maj" if v["role"] == "majority" else "dis"].append((v["judge"], p, int(float(v["vote"]))))
        maj_p = {p for _, p, _ in side["maj"]}; dis_p = {p for _, p, _ in side["dis"]}
        rank_cross = [f"{v['judge']}(top-liberal){'-'}" for v in vs if v["role"] in ("majority", "dissent") and v["judge"].upper() in top_lib and float(v["vote"]) < 0] + \
                     [f"{v['judge']}(top-conservative)+" for v in vs if v["role"] in ("majority", "dissent") and v["judge"].upper() in top_con and float(v["vote"]) > 0]
        cross = [] if (maj_p & dis_p) else [(j, p, x) for j, p, x in side["maj"] + side["dis"] if (p == "R" and x > 0) or (p == "D" and x < 0)]   # R vs R / D vs D: no party signal
        if not cross and not rank_cross:
            continue
        maj_cross = [t for t in cross if t in side["maj"]]
        pattern = "partial" if cross else "rank_only"
        if cross and side["maj"] and len(maj_cross) == len(side["maj"]):
            pattern = "all_R_liberal" if maj_cross[0][1] == "R" else "all_D_conservative"
        fmt = lambda L: "; ".join(f"{j}({p}){'+' if x > 0 else '-' if x < 0 else '0'}" for j, p, x in L)
        rows.append({
            "pattern": pattern, "filename": fn, "year": c["year"], "title": c["title"], "docket": c["docket"],
            "direction": c["direction"], "issue": c["issue"], "secondary_issue": c["secondary_issue"],
            "claim_succeeded": c["claim_succeeded"], "disposition": c["disposition"], "confidence": c["confidence"],
            "reason": c["reason"], "needs_review": c["needs_review"], "contested": c.get("contested", ""), "panel_size": c["panel_size"],
            "judges": c["judges"], "dissenters": c["dissenters"], "dissenters_in_part": c["dissenters_in_part"],
            "majority_judges_party_vote": fmt(side["maj"]), "dissent_judges_party_vote": fmt(side["dis"]),
            "cross_voters": fmt(cross), "rank_cross": "; ".join(rank_cross), "pseudo_summary": pseudo.get(fn, ""),
            "correct_direction": "", "notes": ""})
    if a.strict:
        rows = [r for r in rows if r["pattern"] in ("all_R_liberal", "all_D_conservative")]
    order = {"all_R_liberal": 0, "all_D_conservative": 0, "partial": 1, "rank_only": 2}
    rows.sort(key=lambda r: (order[r["pattern"]], r["year"], r["filename"]))
    out = Path(a.out) if a.out else d / f"party_audit_c{a.court}.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["pattern"]); w.writeheader(); w.writerows(rows)
    n_all = sum(r["pattern"] != "partial" for r in rows)
    print(f"{len(rows)} cases flagged ({n_all} all-majority-cross) of {len(votes)} with votes -> {out}")
    miss = sorted({v["judge"] for vs in votes.values() for v in vs} - set(parties))
    if miss:
        print("judges with no D/R party on file (ignored):", ", ".join(miss[:40]))


if __name__ == "__main__":
    main()

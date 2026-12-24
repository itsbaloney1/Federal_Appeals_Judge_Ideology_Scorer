"""
crosscheck_ca7.py -- compare the parser's dissenters with the 7th Circuit's own index.

The court's opinion links carry the judge and role:  ...Path=Y2022/D12-15/C:22-1301:J:St__Eve:condis:T:...   role = aut | per | condis
(condis = that judge wrote a concurring and/or dissenting opinion in the case).  fetch_opinions.py saves every (docket, judge, role) it saw to
c7/<year>/ca7_roles.csv.  This script joins that with c7/combined/case_codings.csv and flags disagreements:

  missed_dissent?               the index lists a dissenting writer but the parser found no dissenter
  dissent_no_index_writer       the parser found a dissent but the index lists no separate writer at all
  parsed_not_dissent_in_index:X the parser says X dissented; the index lists dissents by others but not X
  index_dissent_not_parsed:X    the index lists X as dissenting but the parser did not (a real miss, or X dissented only in part)
"""
from __future__ import annotations

import argparse
import re
import csv
import glob
from collections import defaultdict
from pathlib import Path

from summary_analyzer import normalize_judge


_MAJORITY_ROLES = {"aut", "per", ""}


def load_roles(base: Path):
    roles = defaultdict(list)                                   # docket -> [(JUDGEKEY, role, note)]
    seen = set()
    for f in glob.glob(str(base / "c7" / "*" / "ca7_roles.csv")) + glob.glob(str(base / "c7" / "ca7_roles.csv")):
        for r in csv.DictReader(open(f, encoding="utf-8")):
            k = (r["docket"], r["judge"], r["role"])
            if k in seen:
                continue
            seen.add(k)
            roles[r["docket"]].append((normalize_judge(r["judge"]), r["role"], r.get("note", "")))
    return roles


_NOTE_ITEM = re.compile(r"(?P<who>[A-Za-z.\-' ]{2,40}?)\s+(?P<verb>dissents?(?: in part)?|concurs?(?: in part)?|concurring|dissenting)\b", re.I)


def _kinds_for(role, judge, note):
    """[(JUDGEKEY, kind)] from one index row.  kind: dissent | partial | concur | separate.  The row text ("Ripple dissents") names the judge
    and wins over the URL's judge/role; role codes seen so far: aut, per, condis."""
    out = []
    for m in _NOTE_ITEM.finditer(note or ""):
        v = m.group("verb").lower()
        out.append((normalize_judge(m.group("who")), "partial" if "in part" in v else "dissent" if v.startswith("dissent") else "concur"))
    if out:
        return out
    r = (role or "").lower()
    if r in _MAJORITY_ROLES:
        return []
    return [(judge, "partial" if r == "condis" else "dissent" if r.startswith("dis") else "concur" if r.startswith("con") else "separate")]


def crosscheck(cases, roles):
    out = []
    for c in cases:
        docket = c.get("docket") or c["filename"].replace("ca7_", "").replace(".pdf", "")
        rs = roles.get(docket)
        if not rs:
            continue
        kinds = {}
        for r in rs:
            note = r[2] if len(r) > 2 else ""
            for j, k in _kinds_for(r[1], r[0], note):
                if kinds.get(j) not in ("dissent", "partial") or k in ("dissent", "partial"):
                    kinds[j] = k
        diss_idx = {j for j, k in kinds.items() if k in ("dissent", "partial")}
        other_idx = {j for j, k in kinds.items() if k in ("concur", "separate")}
        dis = {x for x in (c.get("dissenters") or "").split(";") if x}
        part = {x for x in (c.get("dissenters_in_part") or "").split(";") if x}
        allp = dis | part
        flags = []
        if diss_idx and not allp:
            flags.append("missed_dissent?")
        if allp and not (diss_idx or other_idx):
            flags.append("dissent_no_index_writer")
        if diss_idx:
            for j in sorted(allp - diss_idx):
                flags.append(f"parsed_not_dissent_in_index:{j}")
            for j in sorted(diss_idx - allp):
                flags.append(f"index_dissent_not_parsed:{j}")
        if flags:
            out.append({"filename": c["filename"], "docket": docket, "title": c.get("title", ""),
                        "index_writers": ";".join(f"{j}:{k}" for j, k in sorted(kinds.items())),
                        "parsed_dissenters": ";".join(sorted(dis)), "parsed_in_part": ";".join(sorted(part)), "flags": " ".join(flags)})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-dir", default=".")
    a = ap.parse_args()
    base = Path(a.base_dir)
    roles = load_roles(base)
    f = base / "c7" / "combined" / "case_codings.csv"
    if not roles or not f.exists():
        raise SystemExit("need c7/<year>/ca7_roles.csv (from fetch_opinions.py 7 YEAR) and c7/combined/case_codings.csv (from analyze_opinions.py)")
    cases = list(csv.DictReader(open(f, encoding="utf-8")))
    res = crosscheck(cases, roles)
    o = base / "c7" / "combined" / "ca7_crosscheck.tsv"
    with open(o, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["filename", "docket", "title", "index_writers", "parsed_dissenters", "parsed_in_part", "flags"], delimiter="\t")
        w.writeheader(); w.writerows(res)
    n = sum(1 for c in cases if (c.get("docket") or c["filename"]) and roles.get(c.get("docket") or c["filename"].replace("ca7_", "").replace(".pdf", "")))
    print(f"{n} cases matched the index; {len(res)} flagged -> {o}")
    codes = defaultdict(int)
    for rs in roles.values():
        for r in rs:
            codes[r[1]] += 1
    print("role codes in the index:", dict(codes))
    kinds = defaultdict(int)
    for r in res:
        for fl in r["flags"].split():
            kinds[fl.split(":")[0]] += 1
    for k, v in sorted(kinds.items()):
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()

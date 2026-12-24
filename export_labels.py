"""
export_labels.py -- turn your labelled disagreements into test sets, so every later change to the classifier is checked against
the cases YOU judged (and so you can send them to me to learn from).

    python export_labels.py 6 2019-2023 --old-project C:\\path\\to\\old_project

Reads c6/combined/disagreements_<years>.tsv (rows where `human_dir` is filled).  Writes next to it:
    labels_<years>_pseudo.json   summary = what the NEW method reads (pseudo-summary of the opinion)
    labels_<years>_old.json      summary = the saved Justia summary (the OLD method's input)
Each file is a list of {id, summary, title, dir, issue, note}; run the classifier on them with
    python evaluate.py c6/combined/labels_2019-2023_pseudo.json -v
and compare with `... _old.json`.  `human_issue` (if filled) becomes `issue`, `note` is your reasoning.
"""
import argparse
import csv
import json
from pathlib import Path

from summary_analyzer import parse_file

BASE_DIR = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("court")
ap.add_argument("years")
ap.add_argument("--old-project", required=True)
a = ap.parse_args()
out = BASE_DIR / f"c{a.court}" / "combined"
rows = [r for r in csv.DictReader(open(out / f"disagreements_{a.years}.tsv", encoding="utf-8"), delimiter="\t") if r["human_dir"].strip() != ""]
pseudo = {r["filename"]: r["pseudo_summary"] for r in csv.DictReader(open(out / "pseudo_summaries.tsv", encoding="utf-8"), delimiter="\t")}
cases_p, cases_o = [], []
for r in rows:
    old_path = Path(a.old_project) / f"c{a.court}" / r["year"] / "summaries" / r["old_file"]
    old_summary = parse_file(old_path)["Summary"] if old_path.exists() else r.get("old_summary", "")
    base = {"title": Path(r["old_file"]).stem, "dir": int(float(r["human_dir"])), "note": r.get("note", "")}
    if r.get("human_issue", "").strip():
        base["issue"] = r["human_issue"].strip()
    cases_p.append({**base, "id": r["new_file"], "summary": pseudo.get(r["new_file"], r["new_pseudo_summary_end"])})
    cases_o.append({**base, "id": r["old_file"], "summary": old_summary})
for name, cases in (("pseudo", cases_p), ("old", cases_o)):
    path = out / f"labels_{a.years}_{name}.json"
    path.write_text(json.dumps(cases, indent=1), encoding="utf-8")
    print(f"wrote {len(cases)} cases -> {path}")

"""
bulk_extract.py -- pull one circuit-year out of CourtListener's free BULK files (no API, no request limits).

Download these from https://www.courtlistener.com/help/api/bulk-data/ (the newest dated set, free, CSV compressed with bz2):
    dockets-YYYY-MM-DD.csv.bz2   opinion-clusters-YYYY-MM-DD.csv.bz2   opinions-YYYY-MM-DD.csv.bz2
(They are big -- the opinions file is by far the largest.  Nothing needs to be unpacked; this script streams the .bz2 files.)

    python bulk_extract.py 1-11 2019-2023 --dockets  # or just: 6 2022 dockets-2026-09-30.csv.bz2 --clusters opinion-clusters-2026-09-30.csv.bz2 \\
                                  --opinions opinions-2026-09-30.csv.bz2

Three streaming passes TOTAL, whatever the number of circuits/years (the opinions pass takes longest) then writes
c6/2022/opinions/<docket> <case name>.txt  -- one text file per case: a small header (case name, docket, panel taken from the
cluster's `judges` field) followed by the lead opinion, concurrences and dissents.  Then run analyze_opinions.py as usual.
Column names follow CourtListener's schema (dockets.court_id, clusters.docket_id/date_filed/judges, opinions.cluster_id/type/
plain_text/html*); if a column is missing the script says which.
"""
import argparse
import bz2
import csv
import html
import re
import sys
from pathlib import Path

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))
TEXT_COLUMNS = ["plain_text", "html_with_citations", "html", "html_lawbox", "html_columbia", "html_anon_2020", "xml_harvard"]


def open_csv(path: str):
    f = bz2.open(path, "rt", encoding="utf-8", newline="") if str(path).endswith(".bz2") else open(path, encoding="utf-8", newline="")
    return csv.DictReader(f), f


def need(reader, cols, name):
    missing = [c for c in cols if c not in (reader.fieldnames or [])]
    if missing:
        raise SystemExit(f"{name}: missing column(s) {missing}; found {reader.fieldnames}")


def to_text(row: dict) -> str:
    for col in TEXT_COLUMNS:
        v = (row.get(col) or "").strip()
        if v:
            if col != "plain_text":
                v = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>", "\n", v)
                v = html.unescape(re.sub(r"<[^>]+>", "", v))
            return v
    return ""


def clean_name(s: str) -> str:
    return re.sub(r"[^\w .,'&-]", " ", s).strip()[:120]


def panel_line(judges: str) -> str:
    names = [x.strip() for x in re.split(r",|;|\band\b", judges or "") if x.strip()]
    return f"Before: {', '.join(names[:-1])}, and {names[-1]}, Circuit Judges.\n" if len(names) >= 2 else ""


def parse_range(spec: str) -> list[int]:
    """'6' -> [6]; '1-11' -> 1..11; '1,3,9' -> [1,3,9]; '2019-2023' -> years."""
    out = []
    for part in str(spec).split(","):
        m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", part)
        out += list(range(int(m.group(1)), int(m.group(2)) + 1)) if m else [int(part)]
    return out


def extract_many(courts, years, dockets, clusters, opinions, root: Path, log=print):
    """One pass over each file for ALL requested courts and years.  Opinion text is written to disk as it streams (parts
    folder), so memory stays small even for 11 circuits x 5 years.  Output: root/c<N>/<year>/opinions/<docket> <name>.txt"""
    ids = {f"ca{c}": c for c in courts}
    years = {str(y) for y in years}
    r, f = open_csv(dockets); need(r, ["id", "court_id"], "dockets")
    dk = {row["id"]: row for row in r if row["court_id"] in ids}; f.close()
    log(f"dockets: {len(dk)} for {', '.join(sorted(ids))}")
    r, f = open_csv(clusters); need(r, ["id", "docket_id", "date_filed"], "clusters")
    cl = {row["id"]: row for row in r if row["docket_id"] in dk and (row["date_filed"] or "")[:4] in years}; f.close()
    log(f"clusters: {len(cl)} filed in the requested years")
    parts = root / ".bulk_parts"
    parts.mkdir(parents=True, exist_ok=True)
    r, f = open_csv(opinions); need(r, ["cluster_id", "type"], "opinions")
    k = 0
    for row in r:
        if row["cluster_id"] in cl:
            t = to_text(row)
            if t:
                k += 1
                (parts / f"{row['cluster_id']}__{row['type']}__{k}.txt").write_text(t, encoding="utf-8")
    f.close()
    by: dict[str, list] = {}
    for pf in parts.glob("*.txt"):
        cid, typ, n = pf.stem.split("__")
        by.setdefault(cid, []).append((typ, int(n), pf))
    counts: dict[tuple, int] = {}
    for cid, ops in by.items():
        c, d = cl[cid], dk[cl[cid]["docket_id"]]
        court, year = ids[d["court_id"]], c["date_filed"][:4]
        out = root / f"c{court}" / year / "opinions"
        out.mkdir(parents=True, exist_ok=True)
        name = clean_name(c.get("case_name") or d.get("case_name") or cid)
        ops.sort(key=lambda x: (x[0], x[1]))   # codes like 020lead < 030concurrence < 040dissent keep the usual order
        head = f"Caption: {name}\nNo. {d.get('docket_number', '')}\n{panel_line(c.get('judges', ''))}\n"
        body = "\n\n".join(pf.read_text(encoding="utf-8") for _, _, pf in ops)
        (out / f"{clean_name(d.get('docket_number', ''))} {name}.txt").write_text(head + body, encoding="utf-8")
        counts[(court, year)] = counts.get((court, year), 0) + 1
    for pf in parts.glob("*.txt"):
        pf.unlink()
    try:
        parts.rmdir()
    except OSError:
        pass
    for (court, year), n in sorted(counts.items()):
        log(f"  c{court} {year}: {n} case files")
    log(f"wrote {sum(counts.values())} case files")
    return sum(counts.values())


def published_dockets(courts, years, dockets, clusters, published_only=True, log=print):
    """Docket numbers (e.g. '22-20109') of the court-years' opinions, optionally only PUBLISHED ones.  Needs only the dockets and
    opinion-clusters files (the small ones; no opinions file).  -> {court: {year: [docket numbers]}}"""
    ids = {f"ca{c}": c for c in courts}
    years = {str(y) for y in years}
    r, f = open_csv(dockets); need(r, ["id", "court_id", "docket_number"], "dockets")
    dk = {row["id"]: row for row in r if row["court_id"] in ids}; f.close()
    r, f = open_csv(clusters); need(r, ["docket_id", "date_filed"], "clusters")
    has_status = "precedential_status" in (r.fieldnames or [])
    if published_only and not has_status:
        raise SystemExit("clusters file has no precedential_status column; cannot tell published from unpublished")
    out: dict = {}
    for row in r:
        d = dk.get(row["docket_id"])
        if not d or (row["date_filed"] or "")[:4] not in years:
            continue
        if published_only and (row.get("precedential_status") or "").strip().lower() != "published":
            continue
        for num in re.findall(r"\d{2}-\d{4,6}", d.get("docket_number", "")):          # consolidated dockets list several numbers
            out.setdefault(ids[d["court_id"]], {}).setdefault(row["date_filed"][:4], set()).add(num)
    f.close()
    return {c: {y: sorted(v) for y, v in ys.items()} for c, ys in out.items()}


def extract(court_id, year, dockets, clusters, opinions, out: Path, log=print):
    """Single court-year (kept for compatibility); `out` is the opinions folder."""
    root = out.parent.parent.parent
    n = extract_many([int(court_id[2:])], [year], dockets, clusters, opinions, root, log)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("courts", help="circuit number(s): 6, 1-11, 1,3,9")
    ap.add_argument("years", help="year(s): 2022, 2019-2023")
    ap.add_argument("--dockets", required=True)
    ap.add_argument("--clusters", required=True)
    ap.add_argument("--opinions", help="opinions-*.csv.bz2 (not needed with --list-dockets)")
    ap.add_argument("--list-dockets", metavar="OUT.txt", help="only write the docket numbers (one per line, 'YY-NNNNN') -- needs just dockets + clusters; "
                    "feed the file to  fetch_opinions.py N YEAR --dockets-file OUT.txt  to download exactly those PDFs from the court")
    ap.add_argument("--all-statuses", action="store_true", help="with --list-dockets: include unpublished opinions too (default: published only)")
    a = ap.parse_args()
    if a.list_dockets:
        res = published_dockets(parse_range(a.courts), parse_range(a.years), a.dockets, a.clusters, not a.all_statuses)
        nums = sorted({n for ys in res.values() for v in ys.values() for n in v})
        Path(a.list_dockets).write_text("\n".join(nums) + "\n")
        for c, ys in sorted(res.items()):
            for y, v in sorted(ys.items()):
                print(f"  c{c} {y}: {len(v)} dockets")
        print(f"wrote {len(nums)} docket numbers to {a.list_dockets}")
        return
    if not a.opinions:
        raise SystemExit("--opinions is required unless --list-dockets is given")
    extract_many(parse_range(a.courts), parse_range(a.years), a.dockets, a.clusters, a.opinions, Path(__file__).resolve().parent)


if __name__ == "__main__":
    main()

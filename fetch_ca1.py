"""
fetch_ca1.py -- 1st Circuit opinions.

Index (GET, user-supplied):
  https://www.ca1.uscourts.gov/opn/aci?field_opn_csno_value_op=starts&OPINNUM=&field_opn_short_title_value=&field_opn_issdate_value[min][date]=01/01/2022&field_opn_issdate_value[max][date]=12/31/2023&page=N
Rows: date | opinion PDF link | docket-sheet link | "Short Title<br>District Court".  Pages are 0-based (`page=`).
PDFs:  https://www.ca1.uscourts.gov/sites/ca1/files/opnfiles/22-1121P-01A.pdf   (P = published opinion)
       .../21-1735E-01A.pdf  (E = a corrected/errata version; we keep it only when the docket has no P file in the index)
The index lists published opinions, so no first-page "published" test is needed (keep_all).
Run  `python fetch_opinions.py 1 2022 --probe`  first.  Fallback: --govinfo.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
import time

import fetch_ca6 as ca6
from fetch_ca10 import _get, _load, _save

CA1_BASE = "https://www.ca1.uscourts.gov"
CA1_INDEX = CA1_BASE + "/opn/aci"
_PDF = re.compile(r'href\s*=\s*["\']([^"\']*?/opnfiles/([\w\-]+?)-01A\.pdf)["\']', re.I)
_STEM = re.compile(r"^(\d{2}-\d{3,4})([A-Za-z]*)$")
_DATE = re.compile(r"\b((?:19|20)\d{2})/(\d{2})/(\d{2})\b")


def index_params(year: int, page: int = 0, overrides=None):
    p = {"field_opn_csno_value_op": "starts", "OPINNUM": "", "field_opn_short_title_value": "",
         "field_opn_issdate_value[min][date]": f"01/01/{year}", "field_opn_issdate_value[max][date]": f"12/31/{year}"}
    if page:
        p["page"] = str(page)
    p.update(overrides or {})
    return p


def parse_rows(page_html: str):
    """-> [dict(url, docket, kind, date, title, district)] in page order (kind: the letters after the docket, 'P' / 'E' ...)."""
    out = []
    for chunk in re.split(r"<tr\b", page_html, flags=re.I)[1:] or [page_html]:
        for m in _PDF.finditer(chunk):
            href = htmllib.unescape(m.group(1))
            url = href if href.startswith("http") else CA1_BASE + (href if href.startswith("/") else "/" + href)
            sm = _STEM.match(m.group(2))
            if not sm:
                continue
            d = _DATE.search(chunk)
            date = None
            if d:
                try:
                    date = dt.date(int(d.group(1)), int(d.group(2)), int(d.group(3)))
                except ValueError:
                    pass
            cells = [re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                     for c in re.findall(r"<td\b[^>]*>(.*?)</td>", chunk, re.I | re.S)]
            tm = re.search(r"<td\b[^>]*>([^<]*?(?:\bv\.?\b|\bIn re\b)[^<]*)(?:<br\s*/?>\s*([^<]*))?", chunk, re.I)
            title = re.sub(r"\s+", " ", htmllib.unescape(tm.group(1))).strip() if tm else (cells[-1] if cells else "")
            dist = re.sub(r"\s+", " ", htmllib.unescape(tm.group(2) or "")).strip() if tm else ""
            out.append({"url": url, "docket": sm.group(1), "kind": sm.group(2).upper(), "date": date, "title": title, "district": dist})
    return out


def ca1_name(url: str) -> str:
    m = re.search(r"/opnfiles/(\d{2}-\d{3,4})([A-Za-z]*)-01A\.pdf", url)
    return f"ca1_{m.group(1)}{'' if not m or m.group(2).upper() == 'P' else m.group(2).upper()}.pdf" if m else re.sub(r"[^\w.\-]+", "_", url.split("/")[-1])


def choose(rows):
    """One URL per docket: the P file; an E (errata) file only when the docket has no P in the index.  Preserves order."""
    has_p = {r["docket"] for r in rows if r["kind"] == "P"}
    seen, out = set(), []
    for r in rows:
        if r["kind"] != "P" and r["docket"] in has_p:
            continue
        if r["url"] not in seen:
            seen.add(r["url"]); out.append(r)
    return out


def ca1_urls(session, year, delay=1.0, log=print, sleep=time.sleep, state_path=None, overrides=None, max_pages=80):
    """All 1st Circuit opinion URLs issued in `year`, checkpointed per page.  Stops at the first empty or repeated page."""
    st = _load(state_path)
    rows, page = [], 0
    if st and st.get("year") == year:
        rows, page = list(st["rows"]), st["next_page"]
        log(f"  CA1 {year}: resuming at page {page}, {len(rows)} rows")
    seen = {r["url"] for r in rows}
    while page < max_pages:
        sleep(delay)
        rr = _get(session, CA1_INDEX, index_params(year, page, overrides))
        rr.raise_for_status()
        got = [r for r in parse_rows(rr.text) if r["date"] is None or r["date"].year == year]
        new = [r for r in got if r["url"] not in seen]
        if not new:
            break
        for r in new:
            seen.add(r["url"]); rows.append({**r, "date": r["date"].isoformat() if r["date"] else ""})
        page += 1
        log(f"  CA1 page {page}: {len(new)} new ({len(rows)} total)")
        _save(state_path, {"year": year, "rows": rows, "next_page": page})
    return choose(rows)

"""
fetch_ca11.py -- 11th Circuit published opinions.

Listing:  https://media.ca11.uscourts.gov/opinions/pubnew/logname.php?begin=N     20 rows per page, NEWEST first (begin = 0, 20, 40 ...)
          columns: case name (the PDF link), appeal no., district docket, decision type, Filed Date (MM-DD-YYYY), author.
PDFs:     https://media.ca11.uscourts.gov/opinions/pub/files/<appeal number without dash>.pdf    (e.g. 202512801.pdf)
          Rehearing opinions end in .reh.pdf; they are skipped unless include_rehearing=True.  Consolidated appeals share one PDF (deduplicated).
Everything under /opinions/pub/ is a published opinion, so no page-1 check is needed.
Page numbers drift as decisions are added, so the year is found by binary search at run time and checkpointed.
Always run  `python fetch_opinions.py 11 2025 --probe`  first: it fetches one listing page and prints what was parsed.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
import time

import fetch_ca6 as ca6
from fetch_ca10 import _get, _load, _save, download_published

CA11_LIST = "https://media.ca11.uscourts.gov/opinions/pubnew/logname.php"
PER_PAGE = 20
_PDF = re.compile(r'href="([^"]*?/opinions/pub/files/[\w.\-]+\.pdf)"', re.I)
_DATE = re.compile(r"\b(\d{1,2})-(\d{1,2})-((?:19|20)\d{2})\b")


def ca11_parse_page(page_html: str, include_rehearing=False):
    """-> [(absolute pdf url, filed date | None)] in page order, one entry per distinct PDF."""
    ms = list(_PDF.finditer(page_html))
    out, seen = [], set()
    for i, m in enumerate(ms):
        url = htmllib.unescape(m.group(1))
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("/"):
            url = "https://media.ca11.uscourts.gov" + url
        end = ms[i + 1].start() if i + 1 < len(ms) else len(page_html)
        blob = re.sub(r"<[^>]+>", " ", page_html[m.end():min(end, m.end() + 1500)])
        d = _DATE.search(blob)
        date = None
        if d:
            try:
                date = dt.date(int(d.group(3)), int(d.group(1)), int(d.group(2)))
            except ValueError:
                pass
        if url in seen or (url.lower().endswith(".reh.pdf") and not include_rehearing):
            continue
        seen.add(url)
        out.append((url, date))
    return out


def ca11_urls(session, year: int, delay=1.0, log=print, sleep=time.sleep, state_path=None, include_rehearing=False):
    """All 11th Circuit published-opinion PDFs filed in `year`."""
    lo_d, hi_d = dt.date(year, 1, 1), dt.date(year, 12, 31)
    cache = {}

    def page(p):
        if p not in cache:
            sleep(delay)
            r = _get(session, CA11_LIST, {"begin": p * PER_PAGE, "num": p + 1, "numBegin": 1})
            r.raise_for_status()
            cache[p] = ca11_parse_page(r.text, include_rehearing)
        return cache[p]

    st = _load(state_path)
    if st and st.get("year") == year:
        if st.get("complete"):
            log(f"  CA11 {year}: listing already complete in checkpoint ({len(st['urls'])} URLs); use --refresh to re-scan")
            return list(st["urls"])
        out, p = list(st["urls"]), int(st["next_page"])
        log(f"  CA11 {year}: resuming at page {p} ({len(out)} URLs so far)")
    else:
        lo, hi = 0, 2000                                  # newest first: find the first page that is not entirely newer than the year
        while lo < hi:
            mid = (lo + hi) // 2
            ents = page(mid)
            ds = [d for _, d in ents if d]
            if not ents:
                hi = mid
            elif ds and min(ds) > hi_d:
                lo = mid + 1
            else:
                hi = mid
        p, out = max(0, lo - 1), []
        log(f"  CA11 {year}: the year starts around listing page {p}")
    seen = set(out)
    while True:
        ents = page(p)
        dates = [d for _, d in ents if d]
        for u, d in ents:
            if d and lo_d <= d <= hi_d and u not in seen:
                seen.add(u); out.append(u)
        complete = (not ents) or (bool(dates) and max(dates) < lo_d)
        log(f"  CA11 page {p}: {len(ents)} entries, {len(out)} in {year} so far")
        _save(state_path, {"year": year, "next_page": p + 1, "urls": out, "complete": complete})
        cache.pop(p, None)
        if complete:
            return out
        p += 1


def ca11_name(url: str) -> str:
    return "ca11_" + url.rsplit("/", 1)[-1]

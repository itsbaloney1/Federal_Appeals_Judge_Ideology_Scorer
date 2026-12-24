"""
fetch_ca8.py -- 8th Circuit opinions.

Index: https://www.ca8.uscourts.gov/monthyear  ->  form submitting theMM=01&theYY=2022&A1=Get+Opinions to
       https://ecf.ca8.uscourts.gov/cgi-bin/opnByMM.pl   (GET or POST: tried in that order; the probe reports which one answers)
Opinion PDFs:  https://ecf.ca8.uscourts.gov/opndir/22/01/211014P.pdf   = docket 21-1014, suffix P (published); U = unpublished.
Only P files are kept (--all-kinds keeps every suffix).  One request per month, checkpointed.
The court's PDF server reportedly opens in Internet Explorer but not Chrome; we send our normal request headers and make NO attempt to
imitate a browser -- if the server refuses, the run stops (HTTP 403 etc.) and GovInfo (--govinfo) is the fallback.
I could not see the live month page: run  `python fetch_opinions.py 8 2022 --probe`  first (saves ca8_probe.html).
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
import time
from urllib.parse import urljoin

import fetch_ca6 as ca6
from fetch_ca10 import _load, _save, HEADERS

CA8_MONTH_FORM = "https://www.ca8.uscourts.gov/monthyear"
CA8_CGI = "https://ecf.ca8.uscourts.gov/cgi-bin/opnByMM.pl"
CA8_BASE = "https://ecf.ca8.uscourts.gov"
_LINK = re.compile(r"""href\s*=\s*["']?([^"'\s>]*?/opndir/(\d{2})/(\d{2})/(\d{2})(\d{4})([A-Za-z]*)\.pdf)["']?""", re.I)


def month_params(year: int, month: int):
    return {"theMM": f"{month:02d}", "theYY": str(year), "A1": "Get Opinions"}


def parse_rows(page_html: str):
    """-> [dict(url, docket, kind, yy, mm, title)] one per distinct opinion link; kind is the letter(s) after the docket (P, U, ...)."""
    out, seen = [], set()
    for m in _LINK.finditer(page_html):
        url = urljoin(CA8_BASE + "/", htmllib.unescape(m.group(1)))
        if url in seen:
            continue
        seen.add(url)
        tail = page_html[m.end(): m.end() + 400]
        title = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", tail.split("</tr", 1)[0]))).strip()[:120]
        out.append({"url": url, "docket": f"{m.group(4)}-{m.group(5)}", "kind": m.group(6).upper(), "yy": m.group(2), "mm": m.group(3), "title": title})
    return out


def ca8_name(url: str) -> str:
    m = re.search(r"/opndir/\d{2}/\d{2}/(\d{2})(\d{4})[A-Za-z]*\.pdf", url)
    return f"ca8_{m.group(1)}-{m.group(2)}.pdf" if m else re.sub(r"[^\w.\-]+", "_", url.split("/")[-1])


def fetch_month(session, year: int, month: int):
    """GET first, then POST if the GET shows no opinion links.  -> (response, method used)"""
    p = month_params(year, month)
    r = session.get(CA8_CGI, params=p, headers=HEADERS, timeout=90)
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise ca6.Stop(f"HTTP {r.status_code} from {CA8_CGI}: the site is refusing/limiting us; not retrying")
    if parse_rows(r.text):
        return r, "GET"
    r2 = session.post(CA8_CGI, data=p, headers=HEADERS, timeout=90)
    if r2.status_code in (403, 429) or r2.status_code >= 500:
        raise ca6.Stop(f"HTTP {r2.status_code} from {CA8_CGI}: the site is refusing/limiting us; not retrying")
    return (r2, "POST") if parse_rows(r2.text) else (r, "GET")


def ca8_urls(session, year: int, delay=1.0, log=print, sleep=time.sleep, state_path=None, keep_all=False):
    """Opinion URLs for `year`: one month page each, checkpointed.  Only suffix P (published) unless keep_all."""
    st = _load(state_path)
    done, rows = set(), []
    if st and st.get("year") == year:
        done, rows = set(st["done"]), list(st["rows"])
        log(f"  CA8 {year}: resuming, {len(done)} months done, {len(rows)} opinions")
    have = {r["url"] for r in rows}
    today = dt.date.today()
    for mth in range(1, 13):
        if dt.date(year, mth, 1) > today or mth in done:
            continue
        sleep(delay)
        r, how = fetch_month(session, year, mth)
        got = parse_rows(r.text)
        new = [x for x in got if (keep_all or x["kind"] == "P") and x["url"] not in have]
        for x in new:
            have.add(x["url"]); rows.append(x)
        kinds = {}
        for x in got:
            kinds[x["kind"] or "-"] = kinds.get(x["kind"] or "-", 0) + 1
        done.add(mth)
        log(f"  CA8 {year}-{mth:02d} ({how}): {len(got)} links, kinds {kinds}; {len(new)} kept ({len(rows)} total)")
        _save(state_path, {"year": year, "done": sorted(done), "rows": rows})
    return rows

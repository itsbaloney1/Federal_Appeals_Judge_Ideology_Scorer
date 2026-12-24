"""
fetch_ca4.py -- 4th Circuit published opinions.

The court's own site serves every opinion at   https://www.ca4.uscourts.gov/opinions/<YY><NNNN>.P.pdf   (published)  or  .U.pdf  (unpublished), back to the
1990s: docket 00-1058 -> 001058.P.pdf;  docket 22-1622 -> 221622.P.pdf   (amended ones can be .p.pdf).  So:
  * candidate dockets come from GovInfo's per-year sitemap (4th Cir. from ~2008), or --ca4-enumerate (try every docket number of that year: slow, but
    works for any year);
  * each candidate is requested as .P.pdf on the court's site.  200 = published and kept; 404 = not published, remembered in .rejected_urls.txt.
No page-1 check is needed.  `--govinfo` instead downloads the GovInfo copy of every candidate and checks page 1 for PUBLISHED (see fetch_govinfo.py).
Files: c4/YEAR/opinions/ca4_YY-NNNNN.pdf.   Run `python fetch_opinions.py 4 2019 --probe` first.
"""
from __future__ import annotations

import re

import fetch_govinfo as gi
from fetch_ca10 import download_published

COURT_PDF = "https://www.ca4.uscourts.gov/opinions/{yy}{seq}.P.pdf"
SITEMAP = gi.SITEMAP.replace("{code}", "ca4")
PDF = gi.PDF
_PKG = re.compile(r"USCOURTS-ca4-(\d{2})-(\d{3,6})")


def ca4_parse_sitemap(xml: str):
    return gi.parse_sitemap(xml, "ca4")


def ca4_urls(session, year: int, delay=1.0, sleep=None):
    import time
    return gi.urls_for(session, "4", year, delay, sleep or time.sleep)


def ca4_name(url: str) -> str:
    return gi.namer_for("4")(url)


def docket_of(pkg: str):
    m = _PKG.search(pkg)
    return (m.group(1), int(m.group(2))) if m else None


def court_url(yy: str, seq: int) -> str:
    return COURT_PDF.format(yy=yy, seq=f"{seq:04d}")        # 4 digits (22-1622 -> 221622); 5-digit sequences stay 5


def court_name(url: str) -> str:
    m = re.search(r"/opinions/(\d{2})(\d{4,5})\.[Pp]\.pdf", url)
    return f"ca4_{m.group(1)}-{int(m.group(2)):05d}.pdf" if m else url.rsplit("/", 1)[-1]


def candidate_urls(session, year: int, delay=1.0, enumerate_to=0, sleep=None):
    """Published-opinion URLs on the court's site to try for `year`."""
    if enumerate_to:
        yy = f"{year % 100:02d}"
        return [court_url(yy, n) for n in range(1, enumerate_to + 1)]
    import time
    out = []
    for p in gi.packages(session, "4", year, delay, sleep or time.sleep):
        d = docket_of(p)
        if d:
            out.append(court_url(*d))
    return out


def fetch_year(session, year: int, out, delay=1.0, enumerate_to=0, log=print, sleep=None):
    import time
    urls = candidate_urls(session, year, delay, enumerate_to, sleep)
    log(f"{len(urls)} candidate dockets for {year}; asking the court's site for each .P.pdf (404 = unpublished, remembered)")
    return download_published(urls, out, session, "4", delay, namer=court_name, keep_all=True, reject_missing=True, sleep=sleep or time.sleep, log=log)

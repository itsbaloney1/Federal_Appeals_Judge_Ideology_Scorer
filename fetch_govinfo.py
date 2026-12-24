"""
fetch_govinfo.py -- GovInfo (U.S. Courts Opinions collection) as a backup source for ANY circuit.

    python fetch_opinions.py 6 2019 --govinfo [--probe] [--all-kinds]

Discovery: https://www.govinfo.gov/sitemap/USCOURTS/USCOURTS_<court>_<year>_sitemap.xml   (court = ca1 ... ca11, caDC, caFC; one <loc> per case package)
PDF:       https://www.govinfo.gov/content/pkg/<package>/pdf/<package>-0.pdf              (package = USCOURTS-ca6-18-01234)
GovInfo holds published AND unpublished opinions with no flag in the listing, so each PDF is downloaded, page 1 is read, and only opinions that say
they are published are kept (rules per circuit in fetch_ca10.is_published; a circuit with no rule keeps everything and says so).  Rejected URLs are
remembered in .rejected_urls.txt so a rerun does not refetch them.  Files are named <court>_<YY-NNNNN>.pdf.
Coverage differs by court and starts around 2005-2008.  Not tested live from my sandbox: run with --probe first.
"""
from __future__ import annotations

import re
import time

import fetch_ca6 as ca6
from fetch_ca10 import _get, download_published, is_published, _KNOWN_PUBLISH_RULES

SITEMAP = "https://www.govinfo.gov/sitemap/USCOURTS/USCOURTS_{code}_{year}_sitemap.xml"
PDF = "https://www.govinfo.gov/content/pkg/{pkg}/pdf/{pkg}-0.pdf"


def court_code(court: str) -> str:
    c = str(court).strip().lower().lstrip("c")
    if c in ("dc", "d.c."):
        return "caDC"
    if c in ("fed", "fc", "cafc"):
        return "caFC"
    return f"ca{c}"


def parse_sitemap(xml: str, code: str):
    """-> package ids (USCOURTS-<code>-...) in sitemap order, de-duplicated."""
    rx = re.compile(r"(USCOURTS-" + re.escape(code) + r"-[\w\-]+?)(?=[<\"'\s/]|$)")
    out, seen = [], set()
    for m in rx.finditer(xml):
        if m.group(1) not in seen:
            seen.add(m.group(1)); out.append(m.group(1))
    return out


def packages(session, court: str, year: int, delay=1.0, sleep=time.sleep):
    code = court_code(court)
    sleep(delay)
    r = _get(session, SITEMAP.format(code=code, year=year))
    if r.status_code == 404:
        return []
    r.raise_for_status()
    return parse_sitemap(r.text, code)


def urls_for(session, court: str, year: int, delay=1.0, sleep=time.sleep):
    return [PDF.format(pkg=p) for p in packages(session, court, year, delay, sleep)]


def namer_for(court: str):
    code = court_code(court)

    def name(url: str) -> str:
        m = re.search(r"USCOURTS-" + re.escape(code) + r"-([\w\-]+?)-(\d+)\.pdf", url)
        if not m:
            return url.rsplit("/", 1)[-1]
        return f"{code}_{m.group(1)}.pdf" if m.group(2) == "0" else f"{code}_{m.group(1)}_{m.group(2)}.pdf"
    return name


def fetch_year(session, court: str, year: int, out, delay=1.0, keep_all=False, log=print, sleep=time.sleep):
    urls = urls_for(session, court, year, delay, sleep)
    known = str(court).lstrip("cC") in _KNOWN_PUBLISH_RULES
    log(f"{len(urls)} candidate {court_code(court)} PDFs in GovInfo for {year}"
        + ("" if (known or keep_all) else "  (no published-vs-unpublished rule for this circuit yet: keeping ALL of them)"))
    return download_published(urls, out, session, str(court).lstrip("cC"), max(delay, 1.0), namer=namer_for(court), keep_all=keep_all or not known,
                              sleep=sleep, log=log)

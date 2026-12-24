"""
fetch_ca10.py -- listing + published-only download helpers for the 10th Circuit (used by fetch_opinions.py; ca3 lives in fetch_opinions.py).

UNVERIFIED from my sandbox (neither court's site loads there); the page structures below were read from search-engine copies of the pages.
Always run  `python fetch_opinions.py 10 2022 --probe`  (or `3`) first: it fetches ONE listing page and prints what was parsed.

10th Cir.  https://www.ca10.uscourts.gov/opinions-page?page=N   10 opinions per page, OLDEST first (page 0 = 2001/2007), links like
           /sites/ca10/files/opinions/01018548294.pdf with text "10-6121 - Leyja v. Parker [9822539] 12/09/2010".
           The listing does NOT say published/unpublished, and page numbers drift as new decisions are added, so the year is
           located by binary search at run time.  Published opinions carry a line "PUBLISH" on page 1 of the PDF.
Published-only is done by reading the first page of each PDF as it arrives; rejected URLs are remembered so a rerun skips them.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import io
import json
import re
import time
from pathlib import Path

import fetch_ca6 as ca6

HEADERS = ca6.HEADERS
CA10_LIST = "https://www.ca10.uscourts.gov/opinions-page"
CA10_BASE = "https://www.ca10.uscourts.gov"


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")) if path and Path(path).exists() else None
    except Exception:
        return None


def _save(path, state):
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)


def _get(session, url, params=None):
    r = session.get(url, params=params, headers=HEADERS, timeout=90)
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise ca6.Stop(f"HTTP {r.status_code} from {url}: the site is refusing/limiting us; not retrying")
    return r


# ----------------------------------------------------------------------------------------------- 10th Circuit
_A = re.compile(r'<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>(?=(.{0,120}))', re.I | re.S)        # lookahead: trailing text must not swallow the next link


def ca10_parse_page(page_html: str):
    """-> [(absolute pdf url, date | None)] in page order."""
    out = []
    for m in _A.finditer(page_html):
        href = htmllib.unescape(m.group(1))
        if not re.search(r"/sites/ca10/files/opinions/[\w\-]+\.pdf$", href, re.I):
            continue
        url = href if href.startswith("http") else CA10_BASE + (href if href.startswith("/") else "/" + href)
        blob = re.sub(r"<[^>]+>", " ", m.group(2) + " " + m.group(3).split("<a")[0])
        d = re.search(r"\b(\d{1,2})/(\d{1,2})/((?:19|20)\d{2})\b", blob)
        date = None
        if d:
            try:
                date = dt.date(int(d.group(3)), int(d.group(1)), int(d.group(2)))
            except ValueError:
                pass
        out.append((url, date))
    return out


def ca10_urls(session, year: int, delay=1.0, log=print, sleep=time.sleep, state_path=None):
    """All 10th Circuit opinion PDFs dated `year` (published AND unpublished: the listing does not tell them apart)."""
    lo_d, hi_d = dt.date(year, 1, 1), dt.date(year, 12, 31)
    cache = {}

    def page(p):
        if p not in cache:
            sleep(delay)
            r = _get(session, CA10_LIST, {"page": p})
            r.raise_for_status()
            cache[p] = ca10_parse_page(r.text)
        return cache[p]

    st = _load(state_path)
    if st and st.get("year") == year:
        if st.get("complete"):
            log(f"  CA10 {year}: listing already complete in checkpoint ({len(st['urls'])} URLs); use --refresh to re-scan")
            return list(st["urls"])
        out, p = list(st["urls"]), int(st["next_page"])
        log(f"  CA10 {year}: resuming at page {p} ({len(out)} URLs so far)")
    else:
        # The listing runs OLDEST -> NEWEST (page 0 = 2001/2007 entries; verified from a real probe) and page numbers drift as decisions are
        # added, so binary-search for the first page that reaches January 1 of the year.
        lo, hi = 0, 6000
        while lo < hi:
            mid = (lo + hi) // 2
            ds = [d for _, d in page(mid) if d]
            if not page(mid):
                hi = mid                                  # past the end
            elif ds and max(ds) < lo_d:
                lo = mid + 1                              # whole page is older than the year
            else:
                hi = mid
        p, out = max(0, lo - 1), []
        log(f"  CA10 {year}: the year starts around listing page {p}")
    seen = set(out)
    while True:
        ents = page(p)
        dates = [d for _, d in ents if d]
        for u, d in ents:
            if d and lo_d <= d <= hi_d and u not in seen:
                seen.add(u); out.append(u)
        complete = (not ents) or (bool(dates) and min(dates) > hi_d)
        log(f"  CA10 page {p}: {len(ents)} entries, {len(out)} in {year} so far")
        _save(state_path, {"year": year, "next_page": p + 1, "urls": out, "complete": complete})
        cache.pop(p, None)
        if complete:
            return out
        p += 1


# ------------------------------------------------------------------------------------- published-only filter
# circuit -> (regex that marks a PUBLISHED opinion on page 1, regex that marks an UNPUBLISHED one).  Written from how each court labels page 1;
# only 4 and 10 have been checked against real files, the rest are best-effort and are used only by the GovInfo backup (fetch_govinfo.py).
_KNOWN_PUBLISH_RULES = {
    "4": (r"^\s*PUBLISHED\s*$", r"^\s*UNPUBLISHED\s*$"),
    "10": (r"^\s*PUBLISH\s*$", None),
    "11": (r"\[PUBLISH\]", r"\[DO NOT PUBLISH\]"),
    "9": (r"^\s*FOR PUBLICATION\s*$", r"NOT FOR PUBLICATION"),
    "6": (r"RECOMMENDED FOR PUBLICATION", r"NOT RECOMMENDED FOR PUBLICATION"),
    "3": (r"^\s*PRECEDENTIAL\s*$", r"NOT PRECEDENTIAL"),
    "7": (None, r"NONPRECEDENTIAL DISPOSITION|Nonprecedential disposition"),
    "2": (None, r"SUMMARY ORDER"),
    "8": (None, r"^\s*Unpublished\s*$"),
    "5": (None, r"^\s*(?:Unpublished|NOT DESIGNATED FOR PUBLICATION)"),
    "1": (None, r"Not for Publication in West'?s Federal Reporter|NOT FOR PUBLICATION"),
    "dc": (None, r"^\s*Not for publication|NOT FOR PUBLICATION"),
}


def is_published(first_page_text: str, circuit: str) -> bool:
    head = (first_page_text or "")[:2500]
    rule = _KNOWN_PUBLISH_RULES.get(str(circuit).lower())
    if not rule:
        return True
    pub, unpub = rule
    if unpub and re.search(unpub, head, re.M):
        return False
    if pub:
        return bool(re.search(pub, head, re.M))
    return True                                          # only an "unpublished" marker is known: absence of it means published


def first_page_text(data: bytes) -> str:
    import logging
    import pypdf
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        return pypdf.PdfReader(io.BytesIO(data)).pages[0].extract_text() or ""
    except Exception:
        return ""


def download_published(urls, out: Path, session, circuit: str, delay=1.0, namer=None, sleep=time.sleep, log=print,
                       text_of=first_page_text, keep_all=False, reject_missing=False):
    """Download each PDF, keep it only if page 1 says it is published/precedential.  Rejected URLs go to .rejected_urls.txt (never re-fetched)."""
    out.mkdir(parents=True, exist_ok=True)
    rej_path = out / ".rejected_urls.txt"
    rejected = set(rej_path.read_text().split()) if rej_path.exists() else set()
    saved = skipped = unpub = missing = 0
    for i, url in enumerate(urls, 1):
        name = (namer(url) if namer else re.sub(r"[^\w.\-]+", "_", url.rstrip("/").split("/")[-1])) 
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        dest = out / name
        if dest.exists() or url in rejected:
            skipped += 1
            continue
        sleep(delay)
        data = ca6.get_pdf(session, url)
        if not data:
            missing += 1
            if reject_missing:                      # e.g. ca4: no .P.pdf on the court's site = unpublished; never ask again
                with rej_path.open("a") as f:
                    f.write(url + "\n")
            continue
        if keep_all or is_published(text_of(data), circuit):
            tmp = dest.with_suffix(".part"); tmp.write_bytes(data); tmp.replace(dest); saved += 1
        else:
            unpub += 1
            with rej_path.open("a") as f:
                f.write(url + "\n")
        if i % 50 == 0:
            log(f"  {i}/{len(urls)}: {saved} published kept, {unpub} unpublished skipped, {missing} not found, {skipped} already handled")
    log(f"done: {saved} published kept, {unpub} unpublished skipped, {missing} not found, {skipped} already handled")
    return saved

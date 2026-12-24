"""
fetch_cadc.py -- D.C. Circuit opinions (court code `dc`).

Index: https://media.cadc.uscourts.gov/opinions/bydate/2023/9   (one page per month; no pagination)
  each entry: docket (link to the PDF) / caption (optional parenthetical: ORDER, AMENDED OPINION, PUBLIC REISSUED OPINION) / date MM/DD/YYYY
PDFs:  https://media.cadc.uscourts.gov/opinions/docs/2023/09/22-1300-2016387.pdf   (some have no numeric id, e.g. 23-3001.nopassword.pdf)
Rules: "(ORDER)" entries are dropped; a docket listed more than once keeps its plain entry, else the first amended/reissued one.
Unpublished judgments live under /judgments/ and are not fetched.   Run `python fetch_opinions.py dc 2023 --probe` first.  Fallback: --govinfo.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
import time
from urllib.parse import urljoin

import fetch_ca6 as ca6
from fetch_ca10 import _load, _save, HEADERS

CADC_BASE = "https://media.cadc.uscourts.gov"
_A = re.compile(r"""<a\b[^>]*?href\s*=\s*["']?([^"'\s>]*?/opinions/docs/(\d{4})/(\d{2})/([^"'\s>/]+?\.pdf))["']?[^>]*>(.*?)</a>""", re.I | re.S)
_DATE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
_DOCKET = re.compile(r"^(\d{2}-\d{3,5})")


def month_url(year: int, month: int) -> str:
    return f"{CADC_BASE}/opinions/bydate/{year}/{month}"


def parse_rows(page_html: str):
    """-> [dict(url, docket, caption, note, date)] in page order.  `note` = the parenthetical (ORDER, AMENDED OPINION, ...) or ''."""
    out = []
    ms = list(_A.finditer(page_html))
    for i, m in enumerate(ms):
        url = urljoin(CADC_BASE + "/", htmllib.unescape(m.group(1)))
        link_text = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", m.group(5)))).strip()
        end = ms[i + 1].start() if i + 1 < len(ms) else len(page_html)
        tail = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", page_html[m.end(): end]))).strip()
        dm = _DATE.search(tail)
        date = None
        if dm:
            try:
                date = dt.date(int(dm.group(3)), int(dm.group(1)), int(dm.group(2)))
            except ValueError:
                pass
        cap = tail[: dm.start()].strip() if dm else tail[:150]
        note = ""
        pm = re.search(r"\(([A-Z][A-Z ,\-]{2,40})\)\s*$", cap)
        if pm:
            note = pm.group(1).strip()
            cap = cap[: pm.start()].strip()
        dk = _DOCKET.match(link_text) or _DOCKET.match(m.group(4))
        out.append({"url": url, "docket": dk.group(1) if dk else re.sub(r"\.pdf$", "", m.group(4)), "caption": cap, "note": note, "date": date})
    return out


def choose(rows):
    """Drop ORDER entries; per docket keep the plain entry, else the first amended/reissued one.  Page order preserved."""
    rows = [r for r in rows if r["note"].upper() != "ORDER"]
    plain = {r["docket"] for r in rows if not r["note"]}
    seen, out = set(), []
    for r in rows:
        if r["note"] and r["docket"] in plain:
            continue
        if r["docket"] in seen:
            continue
        seen.add(r["docket"]); out.append(r)
    return out


def cadc_name(url: str) -> str:
    m = re.search(r"/opinions/docs/\d{4}/\d{2}/(\d{2}-\d{3,5})", url)
    return f"cadc_{m.group(1)}.pdf" if m else re.sub(r"[^\w.\-]+", "_", url.split("/")[-1])


def fetch_month(session, year: int, month: int):
    r = session.get(month_url(year, month), headers=HEADERS, timeout=90)
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise ca6.Stop(f"HTTP {r.status_code} from {r.url}: the site is refusing/limiting us; not retrying")
    return r


def cadc_urls(session, year: int, delay=1.0, log=print, sleep=time.sleep, state_path=None):
    st = _load(state_path)
    done, rows = set(), []
    if st and st.get("year") == year:
        done, rows = set(st["done"]), list(st["rows"])
        log(f"  DC {year}: resuming, {len(done)} months done, {len(rows)} opinions")
    today = dt.date.today()
    for mth in range(1, 13):
        if dt.date(year, mth, 1) > today or mth in done:
            continue
        sleep(delay)
        r = fetch_month(session, year, mth)
        got = [x for x in parse_rows(r.text) if x["date"] is None or x["date"].year == year]
        for x in got:
            rows.append({**x, "date": x["date"].isoformat() if x["date"] else ""})
        done.add(mth)
        log(f"  DC {year}-{mth:02d}: {len(got)} entries ({len(rows)} total)")
        _save(state_path, {"year": year, "done": sorted(done), "rows": rows})
    for r in rows:
        r["date"] = dt.date.fromisoformat(r["date"]) if r["date"] else None
    return choose(rows)

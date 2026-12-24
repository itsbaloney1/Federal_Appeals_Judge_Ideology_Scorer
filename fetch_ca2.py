"""
fetch_ca2.py -- 2nd Circuit opinions.

Search: the court's dtSearch form (https://ww3.ca2.uscourts.gov/dtSearch/dtisapi6.dll, form on https://ww3.ca2.uscourts.gov/decisions.html).
A search redirects to a result list  /decisions/isysquery/<guid>/1-50/list  ("Documents 1 to 50 of N", "Next 50 documents"); each row is
  docket | caption | date posted (MM-DD-YYYY) | type   e.g.  "23-8121-ag Ramsay v. Bondi 03-27-2026 OPN"
Opinion PDFs:  https://ww3.ca2.uscourts.gov/decisions/OPN/18-1841_opn.pdf   (docket WITHOUT the -cv/-ag suffix; lead docket for consolidated cases)
Only type OPN (precedential) rows are kept; summary orders (SUM/SO) are dropped.  One month per search, checkpointed.
I could not inspect the live form, so field names are auto-detected; run  `python fetch_opinions.py 2 2022 --probe`  first, which prints
the detected form and saves ca2_form.html / ca2_probe.html.  Override with --ca2-param NAME=VALUE (repeatable).  Fallback: --govinfo.
"""
from __future__ import annotations

import calendar
import datetime as dt
import html as htmllib
import re
import time
from urllib.parse import urljoin

import fetch_ca6 as ca6
from fetch_ca10 import _load, _save, HEADERS
from fetch_ca7 import parse_form, date_params

CA2_BASE = "https://ww3.ca2.uscourts.gov"
CA2_FORM = CA2_BASE + "/decisions.html"
CA2_SEARCH = CA2_BASE + "/dtSearch/dtisapi6.dll"
_ROW = re.compile(r"(?<![\d-])(\d{2}-\d{1,5})(?:-[A-Za-z]{1,4})?(?:\s*\((?:L|Con|XAP|CON)\))?[^|]{0,400}?\s(\d{2})-(\d{2})-(\d{4})\s+(OPN|SUM|SO|SUMMARY|[A-Z]{3})\b")
_NEXT = re.compile(r"""href\s*=\s*["']([^"']*?/isysquery/[^"']+?/(\d+)-(\d+)/list/?[^"']*)["']""", re.I)
_HREF_OPN = re.compile(r"""href\s*=\s*["']([^"']*?/(\d{2}-\d{1,5})_opn\.pdf)["']""", re.I)


def _text(page_html: str) -> str:
    t = re.sub(r"<(?:script|style)\b.*?</(?:script|style)>", " ", page_html, flags=re.I | re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", htmllib.unescape(t))


_A_TAG = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)
_CARD_DATE = re.compile(r"Date:\s*(\d{1,2})/(\d{1,2})/(\d{4})", re.I)
_CARD_TYPE = re.compile(r"Type:\s*(Opinion|Summary Order|Summary|[A-Za-z ]{3,20}?)\s*(?:Docket|$|<)", re.I)


def _norm_type(t: str) -> str:
    t = (t or "").strip().lower()
    return "OPN" if t.startswith(("opinion", "opn")) else "SUM" if t.startswith("summ") or t == "sum" else t.upper()[:3]


def parse_cards(page_html: str):
    """The site's current result layout: one card per decision -- 'Docket #: <link> Date: M/D/YYYY Caption: <link> Type: Opinion'.
    The docket text can be BLANK (e.g. caption 'v. Barr'); the docket is then taken from the PDF link's file name (16-3478_opn.pdf).
    -> [dict(docket, date, type, caption, url, href)]; url is the absolute PDF link when the card has one."""
    out = []
    for chunk in re.split(r"Docket(?:\s|&nbsp;|&#160;|\xa0|<[^>]+>)*#\s*(?:<[^>]+>)*\s*:?", page_html, flags=re.I)[1:]:
        flat = _text(chunk)
        dm = _CARD_DATE.search(flat)
        tm = re.search(r"Type:\s*([A-Za-z ]+?)(?:\s{2,}|$|\bDocket\b|\bDate\b)", flat)
        typ = _norm_type(tm.group(1) if tm else "")
        if typ not in ("OPN", "SUM"):                       # label markup differs from what I assumed: look for the words anywhere in the card
            typ = "OPN" if re.search(r"\bOpinion\b", flat) and not re.search(r"Summary Order", flat) else "SUM" if re.search(r"Summary Order", flat) else typ
        hrefs = [(urljoin(CA2_BASE + "/", htmllib.unescape(h)), _text(t)) for h, t in _A_TAG.findall(chunk[:4000])]
        pdf = next((h for h, _ in hrefs if re.search(r"\.pdf(?:$|[?#])", h, re.I)), None)
        docket = None
        for h, _t in hrefs:
            m = re.search(r"(\d{2}[-_]\d{1,5})(?:_[a-z]+)*?_(?:opn|sum)", h, re.I)
            if m:
                docket = m.group(1).replace("_", "-"); break
        if not docket:
            m = re.match(r"\s*(\d{2}-\d{1,5})", flat)
            docket = m.group(1) if m else None
        cap = ""
        cm = re.search(r"Caption:\s*(.*?)\s*Type:", flat)
        if cm:
            cap = cm.group(1).strip()
        if not (dm or docket or pdf):
            continue
        d = None
        if dm:
            try:
                d = dt.date(int(dm.group(3)), int(dm.group(1)), int(dm.group(2)))
            except ValueError:
                pass
        if typ not in ("OPN", "SUM") and pdf:               # the Type label could not be read: the PDF's folder / suffix says it
            typ = "OPN" if re.search(r"/OPN/|_opn", pdf, re.I) else "SUM" if re.search(r"/SUM/|_sum", pdf, re.I) else typ
        url = pdf if (pdf and re.search(r"/decisions/OPN/", pdf, re.I)) else (opinion_url(docket) if docket else pdf)
        out.append({"docket": docket or (re.sub(r"\W+", "_", pdf.split("/")[-1]) if pdf else cap), "date": d, "type": typ, "caption": cap, "url": url or "", "pdf": pdf})
    return out


def parse_rows(page_html: str):
    """-> [dict(docket, date, type, caption, url)] for every result row (all types): the card layout, plus anything only the older
    one-line-row / bare-PDF-link readers find."""
    out = parse_cards(page_html)
    have = {r["docket"] for r in out}
    return out + [r for r in _legacy_rows(page_html) if r["docket"] not in have]


def _legacy_rows(page_html):
    out, seen = [], set()
    t = _text(page_html)
    for m in _ROW.finditer(t):
        try:
            d = dt.date(int(m.group(4)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        seg = t[m.start():m.end()]
        cap = re.sub(r"^\S+(?:\s*\((?:L|Con|XAP|CON)\))?\s*", "", seg)
        cap = re.sub(r"\s*\d{2}-\d{2}-\d{4}\s+\w+$", "", cap).strip()
        key = (m.group(1), d, m.group(5))
        if key in seen:
            continue
        seen.add(key)
        out.append({"docket": m.group(1), "date": d, "type": m.group(5), "caption": cap, "url": opinion_url(m.group(1))})
    for m in _HREF_OPN.finditer(page_html):
        dk = m.group(2)
        if not any(r["docket"] == dk for r in out):
            out.append({"docket": dk, "date": None, "type": "OPN", "caption": "", "url": opinion_url(dk)})
    return out


def opinion_url(docket: str) -> str:
    return f"{CA2_BASE}/decisions/OPN/{docket}_opn.pdf"


def ca2_name(url: str) -> str:
    m = re.search(r"/(\d{2}-\d{1,5})(?:_[a-z]+)*?_opn\.pdf", url)
    return f"ca2_{m.group(1)}.pdf" if m else re.sub(r"[^\w.\-]+", "_", url.split("/")[-1])


def next_url(page_html: str, base: str, last_end: int):
    """The 'Next 50 documents' link: the isysquery list link that starts right after `last_end`."""
    for m in _NEXT.finditer(page_html):
        if int(m.group(2)) == last_end + 1:
            return urljoin(base, htmllib.unescape(m.group(1)))
    return None


def next_link(page_html: str, base: str, last_end: int = 0):
    """Link to the next page of results: an isysquery range link, or any link whose text says Next / > / next page."""
    nu = next_url(page_html, base, last_end) if last_end else None
    if nu:
        return nu
    for h, t in _A_TAG.findall(page_html):
        if re.fullmatch(r"\s*(?:next(?:\s+\d+)?(?:\s+(?:page|documents|results))?|›|»|>|&gt;)\s*", _text(t), re.I) or re.search(r"\bnext\b", _text(t), re.I):
            return urljoin(base, htmllib.unescape(h))
    return None


def month_windows(year: int):
    return [(dt.date(year, m, 1), dt.date(year, m, calendar.monthrange(year, m)[1])) for m in range(1, 13)]


def _check(r, url):
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise ca6.Stop(f"HTTP {r.status_code} from {url}: the site is refusing/limiting us; not retrying")
    return r


LAST_POST: dict = {}
DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")          # the form uses <input type=date>: ISO
REQUESTS = ("",)                                  # "Leave blank to search by date or decision type only"


def search(session, form, start, end, overrides=None, date_fmt="%Y-%m-%d"):
    """Submit the court's search form for [start, end] -> (response, detected (start_field, end_field)).
    Observed form (user's probe): radios datePreset (today|7|30|90|year|custom) and decisionTypeUI (both|summary|opinions); free text `request`;
    StartDate/EndDate.  So we must pick datePreset=custom and decisionTypeUI=opinions, or the dates are ignored."""
    params, names = date_params(form, start, end, None)
    for n in names:
        if n:
            params[n] = (start if n == names[0] else end).strftime(date_fmt)
    if "datePreset" in form["radios"] and "custom" in form["radios"]["datePreset"]:
        params["datePreset"] = "custom"
    if "decisionTypeUI" in form["radios"] and "opinions" in form["radios"]["decisionTypeUI"]:
        params["decisionTypeUI"] = "opinions"
    for opt in re.findall(r"\*\{[0-9a-f]{32}\} OPN", form.get("raw_index", "")):
        params["index"] = opt
    # The page's script (updateDateFilter2) fills this hidden dtSearch filter from the dates; without it the server ignores StartDate/EndDate.
    # Captured from a real browser search: fileConditions = xfilter(date "2022/01/01~~2022/12/31"), dtsPdfWh = "*".
    params["fileConditions"] = f'xfilter(date "{start:%Y/%m/%d}~~{end:%Y/%m/%d}")'
    params["dtsPdfWh"] = "*"
    params.update({k: v for k, v in (overrides or {}).items() if not k.startswith("_")})
    global LAST_POST
    LAST_POST = {k: v for k, v in params.items() if k in ("request", "decisionTypeUI", "datePreset", "StartDate", "EndDate", "index", "fileConditions", "booleanConditions")}
    if form["method"] == "POST":
        r = session.post(form["action"], data=params, headers=HEADERS, timeout=90)
    else:
        r = session.get(form["action"], params=params, headers=HEADERS, timeout=90)
    return follow(session, _check(r, form["action"])), names


_REDIR = [re.compile(r"""http-equiv\s*=\s*["']?refresh["']?[^>]*content\s*=\s*["']?\d*\s*;\s*url\s*=\s*([^"'>\s]+)""", re.I),
          re.compile(r"""location(?:\.href|\.replace\()?\s*=?\s*\(?\s*["']([^"']+)["']""", re.I),
          re.compile(r"""href\s*=\s*["']([^"']*isysquery[^"']*|[^"']*dtisapi6\.dll\?[^"']*)["']""", re.I)]


def follow(session, r, delay=0.5, sleep=time.sleep, hops=3):
    """The dtSearch POST may answer with a tiny page that redirects (meta refresh / JS / link) to the real result list: follow it."""
    for _ in range(hops):
        if parse_rows(r.text) or re.search(r"Documents\s+\d+\s+to\s+\d+\s+of", _text(r.text)):
            return r
        nxt = None
        for rx in _REDIR:
            m = rx.search(r.text)
            if m:
                nxt = urljoin(r.url, htmllib.unescape(m.group(1)))
                break
        if not nxt or nxt == r.url:
            return r
        sleep(delay)
        r = _check(session.get(nxt, headers=HEADERS, timeout=90), nxt)
    return r


def find_variant(session, form, start, end, overrides=None, log=print):
    """Try date formats x request words until the search returns result rows.  -> (overrides dict that worked | None, last response)."""
    last = None
    for req in REQUESTS:
        for fmt in DATE_FORMATS:
            ov = {**(overrides or {}), "request": req}
            if "request" in (overrides or {}):
                ov["request"] = overrides["request"]
            r, _ = search(session, form, start, end, ov, fmt)
            last = r
            rows = parse_rows(r.text)
            log(f"  try request={req!r} dates={fmt}: HTTP {r.status_code}, {len(r.text)} bytes, {len(rows)} rows")
            if rows:
                return {**ov, "_date_fmt": fmt}, r
            if "request" in (overrides or {}):
                break
    return None, last


def get_form(session):
    r = _check(session.get(CA2_FORM, headers=HEADERS, timeout=60), CA2_FORM)
    f = parse_form(r.text, CA2_FORM)
    if f and "dtisapi" not in f["action"].lower() and "dtsearch" not in f["action"].lower():
        # decisions.html may hold several forms; prefer one that posts to the dtSearch dll
        for attrs, body in re.findall(r"<form\b(.*?)>(.*?)</form>", r.text, re.I | re.S):
            if re.search(r"dtisapi|dtsearch", attrs, re.I):
                f = parse_form(f"<form{attrs}>{body}</form>", CA2_FORM)
                break
    return f, r.text


def ca2_rows(session, year, delay=1.0, log=print, sleep=time.sleep, state_path=None, overrides=None, max_pages=200, pages_dir=None):
    """All OPN rows for `year`, checkpointed per month."""
    st = _load(state_path)
    done, rows = set(), []
    if st and st.get("year") == year:
        done, rows = set(st["done"]), list(st["rows"])
        log(f"  CA2 {year}: resuming, {len(done)} months done, {len(rows)} opinions")
    form, _ = get_form(session)
    if not form:
        raise ca6.Stop("could not find the search form on decisions.html -- run --probe and send me ca2_form.html")
    have = {r["docket"] for r in rows}
    ov = dict(overrides or {})
    fmt = (st or {}).get("date_fmt") if st and st.get("year") == year else None
    if not fmt:
        w, _ = find_variant(session, form, dt.date(year, 1, 3), dt.date(year, 1, 31), overrides, log)
        if not w:
            raise ca6.Stop("no date-format / request combination returned results -- run --probe and send me ca2_probe.html")
        fmt = w.pop("_date_fmt"); ov = w
    for a, b in month_windows(year):
        key = a.isoformat()
        if key in done:
            continue
        sleep(delay)
        r, _ = search(session, form, a, b, ov, fmt)
        n, page, seen_pages = 0, 0, {r.url}
        while True:
            got = parse_rows(r.text)
            new = 0
            for x in got:
                k = x["docket"]
                if x["type"] == "OPN" and k not in have and (x["date"] is None or x["date"].year == year):
                    have.add(k); n += 1; new += 1
                    rows.append({**{kk: vv for kk, vv in x.items() if kk != "date"}, "date": x["date"].isoformat() if x["date"] else ""})
            if page == 0:
                from collections import Counter
                log(f"    {key[:7]} page 1: {len(got)} rows parsed, types {dict(Counter(x['type'] for x in got))}, {len(r.text)} bytes")
            if page == 0 and pages_dir is not None:
                pages_dir.mkdir(parents=True, exist_ok=True); (pages_dir / f"{key}_p0.html").write_text(r.text, encoding="utf-8")
            if not got or page >= max_pages:
                break
            m_end = re.search(r"(?:Documents\s+)?\d+\s+to\s+(\d+)\s+of\s+(\d+)", _text(r.text))
            last_end = int(m_end.group(1)) if m_end else 0
            if m_end and last_end >= int(m_end.group(2)):
                break
            nu = next_link(r.text, r.url, last_end)
            if not nu or nu in seen_pages:
                if m_end:
                    log("  (no 'next' link found although more documents are listed -- stopping this month)")
                break
            seen_pages.add(nu)
            sleep(delay)
            r = _check(session.get(nu, headers=HEADERS, timeout=90), nu)
            page += 1
        done.add(key)
        log(f"  CA2 {key[:7]}: {n} new opinions in {page + 1} page(s) ({len(rows)} total)")
        _save(state_path, {"year": year, "done": sorted(done), "rows": rows, "date_fmt": fmt})
    return rows

"""
fetch_ca7.py -- 7th Circuit opinions.

Search (GET, user-confirmed):
  https://media.ca7.uscourts.gov/cgi-bin/OpinionsWeb/processWebInputExternal.pl?Time=any&startDate=2022-01-01&endDate=2022-01-07&Author=any&AuthorName=&Case=any&CaseYear=&CaseNum=&OpsOnly=yes&Submit=Submit
Opinion links:  ...processWebInputExternal.pl?Submit=Display&Path=Y2022/D12-29/C:20-3227:J:Sykes:aut:T:fnOp:N:2981153:S:0
The Path encodes year, filing date, docket, judge and role (aut = authored, per = per curiam, condis = concurring/dissenting).
OpsOnly=yes drops nonprecedential orders; a page-1 check backs that up.  One week per request (checkpointed), so a result cap cannot truncate a year.
Run  `python fetch_opinions.py 7 2022 --probe`  first.  Fallback: --govinfo.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
import time
from urllib.parse import unquote, urljoin

import fetch_ca6 as ca6
from fetch_ca10 import _get, _load, _save, download_published, HEADERS

CA7_FORM = "https://media.ca7.uscourts.gov/opinion.html"
CA7_SEARCH = "https://media.ca7.uscourts.gov/cgi-bin/OpinionsWeb/processWebInputExternal.pl"


def search_params(start: dt.date, end: dt.date, ops_only=True, overrides=None):
    """The court's own search URL (user-confirmed): GET with these parameters; OpsOnly=yes drops nonprecedential orders."""
    p = {"Time": "any", "startDate": start.isoformat(), "endDate": end.isoformat(), "Author": "any", "AuthorName": "",
         "Case": "any", "CaseYear": "", "CaseNum": "", "OpsOnly": "yes" if ops_only else "no", "Submit": "Submit"}
    p.update(overrides or {})
    return p
_PATH = re.compile(r"Path=Y(\d{4})/D(\d{2})-(\d{2})/C:([\dA-Za-z\-]+?)(?::|&|$)", re.I)
_HREF = re.compile(r'href\s*=\s*"([^"]*?(?:processWebInputExternal\.pl|/opinions?/[^"]*\.pdf)[^"]*)"', re.I)


def parse_form(page_html: str, base=CA7_FORM):
    """-> dict(action, method, fields{name: default}, radios{name: [values]}) for the form that has date inputs (else the first form)."""
    forms = re.findall(r"<form\b(.*?)>(.*?)</form>", page_html, re.I | re.S)
    best = None
    for attrs, body in forms:
        if best is None or re.search(r"date|start|begin", body, re.I):
            best = (attrs, body)
            if re.search(r"date|start|begin", body, re.I):
                break
    if not best:
        return None
    attrs, body = best
    act = re.search(r'action\s*=\s*"([^"]*)"', attrs, re.I)
    meth = re.search(r'method\s*=\s*"?(\w+)', attrs, re.I)
    fields, radios = {}, {}
    for m in re.finditer(r"<input\b([^>]*)>", body, re.I):
        a = m.group(1)
        nm = re.search(r'name\s*=\s*"?([^"\s>]+)', a, re.I)
        if not nm:
            continue
        typ = (re.search(r'type\s*=\s*"?(\w+)', a, re.I) or [None, "text"])[1].lower()
        val = htmllib.unescape((re.search(r'value\s*=\s*"([^"]*)"', a, re.I) or [None, ""])[1])
        if typ in ("radio", "checkbox"):
            radios.setdefault(nm.group(1), []).append(val)
            if re.search(r"\bchecked\b", a, re.I):
                fields.setdefault(nm.group(1), val)
        elif typ not in ("submit", "button", "image", "reset"):
            fields[nm.group(1)] = val
    for m in re.finditer(r"<select\b[^>]*name\s*=\s*\"?([^\"\s>]+)[^>]*>(.*?)</select>", body, re.I | re.S):
        opt = re.search(r'<option\b[^>]*value\s*=\s*"([^"]*)"[^>]*selected', m.group(2), re.I)
        fields[m.group(1)] = opt.group(1) if opt else ""
    return {"action": urljoin(base, htmllib.unescape(act.group(1))) if act and act.group(1) else base,
            "method": (meth.group(1).upper() if meth else "GET"), "fields": fields, "radios": radios}


def date_params(form, start: dt.date, end: dt.date, overrides=None):
    """Fill the form's start/end date fields (MM/DD/YYYY) and pick 'opinions only'. -> params dict"""
    p = dict(form["fields"])
    names = list(p) + list(form["radios"])
    s_name = next((n for n in names if re.search(r"start|begin|from|first", n, re.I) and re.search(r"date|dt|time", n, re.I)), None) \
        or next((n for n in names if re.search(r"start|begin|from", n, re.I)), None)
    e_name = next((n for n in names if re.search(r"end|to|last|stop", n, re.I) and re.search(r"date|dt|time", n, re.I)), None) \
        or next((n for n in names if re.search(r"^(end|to)", n, re.I)), None)
    if s_name:
        p[s_name] = start.strftime("%m/%d/%Y")
    if e_name:
        p[e_name] = end.strftime("%m/%d/%Y")
    for n, vals in form["radios"].items():                       # "opinions only" if a radio offers it
        for v in vals:
            if re.search(r"^(op|opinions?)$|opinions?\s*only|^o$", v, re.I):
                p[n] = v
    p.update(overrides or {})
    return p, (s_name, e_name)


_PATHRX = re.compile(r"Path=(Y\d{4}/D\d{2}-\d{2}/[^\"'\s<>&]+)", re.I)


_NOTE = re.compile(r"(?:Opinion|Order)\s+(?P<who>[A-Za-z.\-' ]{2,40}?)\s*(?P<verb>dissents?(?: in part)?|concurs?(?: in part)?|concurring|dissenting)\b", re.I)


def parse_rows(page_html: str):
    """-> [dict(url, date, docket, note)] one per distinct opinion link, in page order.  Finds the Path=... token wherever it sits (quoted, unquoted,
    relative, absolute, URL-encoded), rebuilds the absolute URL from it.  The court lists a case once per author and once more for each dissenter
    ("Ripple dissents"), possibly with the SAME link; those extra rows are kept as `note` text ("Ripple dissents") on the link's entry."""
    text = unquote(htmllib.unescape(page_html))
    out, by_url = [], {}
    for chunk in re.split(r"<tr\b", text, flags=re.I):
        ms = list(_PATHRX.finditer(chunk))
        for m in ms:
            url = f"{CA7_SEARCH}?Submit=Display&Path={m.group(1)}"
            row = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", chunk)).strip() if len(ms) == 1 else ""
            k = _NOTE.search(row)
            note = f"{k.group('who').strip()} {k.group('verb').lower()}" if k else ""
            if url in by_url:
                if note and note not in by_url[url]["note"]:
                    by_url[url]["note"] = (by_url[url]["note"] + "; " + note).strip("; ")
                continue
            pm = _PATH.search(url)
            date = None
            if pm:
                try:
                    date = dt.date(int(pm.group(1)), int(pm.group(2)), int(pm.group(3)))
                except ValueError:
                    pass
            e = {"url": url, "date": date, "docket": pm.group(4) if pm else None, "note": note}
            by_url[url] = e
            out.append(e)
    return out


def parse_results(page_html: str):
    """-> [(absolute url, date | None, docket | None)]  (compat wrapper around parse_rows)"""
    return [(r["url"], r["date"], r["docket"]) for r in parse_rows(page_html)]


def ca7_name(url: str) -> str:
    pm = _PATH.search(url)
    if pm:
        return f"ca7_{pm.group(4)}.pdf"
    return "ca7_" + re.sub(r"[^\w.\-]+", "_", url.rstrip("/").split("/")[-1])[-60:]


def week_windows(year: int, today=None):
    d, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
    today = today or dt.date.today()
    end = min(end, today)
    while d <= end:
        yield d, min(d + dt.timedelta(days=6), end)
        d += dt.timedelta(days=7)


def ca7_urls(session, year: int, delay=1.0, log=print, sleep=time.sleep, state_path=None, overrides=None, ops_only=True):
    """All 7th Circuit opinion URLs filed in `year`, checkpointed per week."""
    st = _load(state_path)
    done, out, notes = set(), [], {}
    if st and st.get("year") == year:
        done, out, notes = set(st["done"]), list(st["urls"]), dict(st.get("notes", {}))
        log(f"  CA7 {year}: resuming, {len(done)} weeks done, {len(out)} URLs")
    seen = set(out)
    for a, b in week_windows(year):
        key = a.isoformat()
        if key in done:
            continue
        sleep(delay)
        rr = _get(session, CA7_SEARCH, search_params(a, b, ops_only, overrides))
        rr.raise_for_status()
        n = 0
        for r in parse_rows(rr.text):
            u, d = r["url"], r["date"]
            if (d is None or d.year == year) and u not in seen:
                seen.add(u); out.append(u); n += 1
            if r["note"] and (d is None or d.year == year):
                old = notes.get(u, "")
                if r["note"] not in old:
                    notes[u] = (old + "; " + r["note"]).strip("; ")
        done.add(key)
        log(f"  CA7 week of {key}: {n} new ({len(out)} total)")
        _save(state_path, {"year": year, "done": sorted(done), "urls": out, "notes": notes})
    return out


_META = re.compile(r"Path=Y(\d{4})/D(\d{2})-(\d{2})/C:([^:&]+):J:([^:&]*):([^:&]*):T:", re.I)


def path_meta(url: str):
    """-> dict(docket, date, judge, role) from a result URL.  role: aut = authored, per = per curiam, condis = concurring/dissenting writing."""
    m = _META.search(url)
    if not m:
        return None
    try:
        d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        d = None
    return {"docket": m.group(4), "date": d.isoformat() if d else "", "judge": m.group(5).replace("__", ". ").replace("_", " "),
            "role": m.group(6).lower(), "url": url}


def write_roles(urls, path, notes=None):
    """Sidecar for crosscheck_ca7.py: one row per (docket, judge, role) seen in the court's index."""
    import csv
    seen, rows = set(), []
    for u in urls:
        m = path_meta(u)
        if m and (m["docket"], m["judge"], m["role"]) not in seen:
            seen.add((m["docket"], m["judge"], m["role"])); m["note"] = (notes or {}).get(u, ""); rows.append(m)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["docket", "date", "judge", "role", "note", "url"])
        w.writeheader(); w.writerows(rows)
    return len(rows)

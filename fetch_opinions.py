"""
fetch_opinions.py -- get opinion PDFs for a circuit-year into  cN/YEAR/opinions/  (generalizes fetch_ca6.py).

    python fetch_opinions.py 9 2022 --probe                          # ca9: look at the official export bucket, saves nothing
    python fetch_opinions.py 9 2022 --export opinions-1.gz opinions-2.gz memoranda-1.gz ...
    python fetch_opinions.py 5 2022 --probe                          # ca5: published opinions only, from the court's /opinions/pub/22/ listing
    python fetch_opinions.py 5 2022                                  # ...download them to c5/2022/opinions/
    python fetch_opinions.py 5 2022 --dockets-file ca5_pub.txt       # ...or exactly the dockets in a list (see below; works even when the listing page 404s)
    python fetch_opinions.py 6 2022                                  # ca6: court's sequential URLs (see fetch_ca6.py)
    python fetch_opinions.py 11 2019-2023                            # a range (or 2019,2021,2023-2024): one year after another; stops if the court refuses us
    python fetch_opinions.py 3 2022 --probe                          # ca3: list precedential opinions for the filing year
    python fetch_opinions.py 3 2022 --ca3-workers 8                  # ca3: concurrent discovery + resumable official PDF downloads
    python fetch_opinions.py 3 2022 --refresh                        # ca3/ca5: rebuild the URL list from the archive
    python fetch_opinions.py 10 2022 --probe                         # ca10: parse one page of the court's opinion listing
    python fetch_opinions.py 4 2019 --probe                          # ca4: dockets from GovInfo's sitemap -> court-site .P.pdf URLs
    python fetch_opinions.py 4 2019                                  # ca4: download the published ones (404 = unpublished), resumable
    python fetch_opinions.py 4 2003 --ca4-enumerate 9999             # ca4, years GovInfo lacks: try every docket number
    python fetch_opinions.py 6 2019 --govinfo                        # ANY court: GovInfo backup (sitemap + PDFs, page-1 published check)
    python fetch_opinions.py 11 2025 --probe                         # ca11: parse one page of the published-opinion log
    python fetch_opinions.py 11 2025                                 # ca11: whole year of published opinions, resumable
    python fetch_opinions.py 10 2022                                 # ca10: whole year; keeps only PUBLISHed opinions (page-1 check), resumable
    python fetch_opinions.py 3 2022 --urls my_urls.txt               # ANY court: download the PDF links listed in a text file

Built-in sources
  * 6th Cir.: sequential file names on opn.ca6.uscourts.gov (unverified from my sandbox; --probe first).
  * 5th Cir.: https://www.ca5.uscourts.gov/opinions/pub/YY/ is a directory listing of PUBLISHED opinions (files like 22-10123-CV0.pdf).
    UNVERIFIED from my sandbox (the site would not load); --probe shows what was parsed.  If the page needs a browser, save it as
    HTML and use links_from_html.py + --urls.  Published only by default: ~half of 6th-Cir. files are unpublished and carry few split votes.
  * 3rd Cir.: the court's official site stores opinion PDFs at https://www2.ca3.uscourts.gov/opinarch/ with filenames
    based on the docket number: YYNNNNp.pdf for precedential opinions and YYNNNNnp.pdf for non-precedential opinions.
    For complete year-by-year discovery, this script uses the Villanova archive linked from the Third Circuit's own FAQ;
    it reads the filed date, docket number, and precedential status there, but downloads the PDF from the CA3 site.
    The year collection is used to discover individual record IDs and metadata in parallel (Villanova is linked from
    the court's own site). The actual PDFs are downloaded only from CA3. Discovery is checkpointed by item ID and
    writes ca3_published_urls.txt; downloads skip existing PDFs and use atomic .part-file replacement. The archive
    is updated monthly.
  * 10th Cir.: the court's paged listing https://www.ca10.uscourts.gov/opinions-page?page=N (oldest first, no published flag), see
    fetch_ca10.py.  The year is found by binary search and checkpointed; each PDF is downloaded, its page 1 read, and kept only if
    it carries a "PUBLISH" line (rejected URLs are remembered in .rejected_urls.txt).  --all-kinds keeps everything.
  * 9th Cir.: the court publishes "Public Data" bulk exports (Opinions, Memoranda; .gz files on the S3 bucket
    circ9-export-public.s3.us-west-2.amazonaws.com, refreshed daily; schema: https://cdn.ca9.uscourts.gov/assets/Public-Data.pdf).
    Each record has `file_name` = PDF path under https://cdn.ca9.uscourts.gov/.  Download the .gz files you want (--probe tries
    to list the bucket; if listing is not allowed, the PDF above names the files) and pass them with --export (local paths or
    URLs).  The script keeps the records of YEAR (year read from the file_name path or a date field) and downloads those PDFs.
    UNVERIFIED: the .gz inner format is not documented -- JSON-lines, JSON array and CSV are all accepted; --probe --export
    FILE prints the first records so we can see.
  * other circuits: no built-in source.  Use --urls, bulk_extract.py (CourtListener bulk files, any circuit), or drop PDFs
    into the folder by hand.

Polite by design: other listing/download paths default to about 1 request/second; CA3 archive metadata uses a bounded
8-worker pool with a short pause between batches. All paths are resumable (existing PDFs are skipped) and stop on
403/429/5xx instead of retrying.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import os
import re
import sys
import time
from pathlib import Path

import fetch_ca6 as ca6

BASE_DIR = Path(__file__).resolve().parent
CA9_CDN = "https://cdn.ca9.uscourts.gov/"
CA5_BASE = "https://www.ca5.uscourts.gov/"
CA9_BUCKET = "https://circ9-export-public.s3.us-west-2.amazonaws.com/"
HEADERS = ca6.HEADERS


def unwrap_dynamo(rec):
    """DynamoDB-export lines look like {"Item": {"file_name": {"S": "..."}, "publish": {"N": "2005..."}}} -> flat dict.
    Anything else is returned unchanged."""
    if isinstance(rec, dict) and isinstance(rec.get("Item"), dict):
        flat = {}
        for k, v in rec["Item"].items():
            if isinstance(v, dict) and len(v) == 1 and next(iter(v)) in ("S", "N", "BOOL", "NULL"):
                flat[k] = next(iter(v.values()))
            else:
                flat[k] = v
        return flat
    return rec


def read_records(path_or_bytes, name: str = ""):
    """Records from a .gz / plain export: JSON lines, a JSON array, or CSV -> list of dicts."""
    raw = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    name = name or (str(path_or_bytes) if not isinstance(path_or_bytes, bytes) else "")
    if raw[:2] == b"\x1f\x8b" or name.endswith(".gz"):
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8", errors="replace").lstrip("﻿").strip()
    if not text:
        return []
    if text[0] == "[":
        return [unwrap_dynamo(r) for r in json.loads(text)]
    if text[0] == "{":
        out = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                out.append(unwrap_dynamo(json.loads(line)))
        return [r for r in out if str(r.get("deleted", "0")) != "1"]
    return list(csv.DictReader(io.StringIO(text)))


def record_year(rec: dict):
    fn = next((v for k, v in rec.items() if k.lower() == "file_name" and v), "")
    m = re.search(r"(?:^|/)((?:19|20)\d{2})/\d{2}/\d{2}/", str(fn))
    if m:
        return int(m.group(1))
    for k, v in rec.items():
        if "date" in k.lower() and v:
            m = re.search(r"\b((?:19|20)\d{2})\b", str(v))
            if m:
                return int(m.group(1))
    return None


def record_file(rec: dict):
    return next((v for k, v in rec.items() if k.lower() == "file_name" and v), None)


def download_urls(urls, out: Path, session, delay=1.0, sleep=time.sleep, log=print, basename_only=False):
    out.mkdir(parents=True, exist_ok=True)
    saved = skipped = missing = 0
    for url in urls:
        if basename_only:
            name = url.rstrip("/").split("/")[-1]
        else:
            name = re.sub(r"[^\w.\-]+", "_", "_".join(url.rstrip("/").split("/")[-4:]))
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        dest = out / name
        if dest.exists():
            skipped += 1
            continue
        sleep(delay)
        data = ca6.get_pdf(session, url)
        if data:
            tmp = dest.with_suffix(".part"); tmp.write_bytes(data); tmp.replace(dest); saved += 1      # never leave a truncated PDF behind
        else:
            missing += 1
        if (saved + missing) % 50 == 0 and (saved + missing):
            log(f"  {saved} saved, {missing} not found, {skipped} already there")
    log(f"done: {saved} saved, {missing} not found, {skipped} already present")
    return saved


def ca5_listing_urls(html: str, base: str = CA5_BASE + "opinions/pub/22/"):
    """PDF links in a 5th Circuit directory listing page (https://www.ca5.uscourts.gov/opinions/pub/22/).  Opinion files are
    named like 22-10123-CV0.pdf (CV civil, CR criminal; the trailing digit counts revisions after rehearing)."""
    from urllib.parse import urljoin
    seen, out = set(), []
    for h in re.findall(r"""href\s*=\s*["']([^"']+?\.pdf)["']""", html, re.I):
        u = urljoin(base, h)
        if u not in seen:
            seen.add(u); out.append(u)
    return out


CA5_SEARCH = CA5_BASE + "opinions"


def ca5_search_page_links(html: str, page_url: str, kind: str = "pub"):
    """-> (all opinion-folder PDFs on the page, those under /opinions/<kind>/).  /opinions/pub/ = published opinions;
    /unpub/, /pord/ (published orders) and /uord/ (unpublished orders) are skipped for kind='pub'."""
    from urllib.parse import urljoin, urlparse
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__(); self.links = []

        def handle_starttag(self, tag, attrs):
            href = dict(attrs).get("href") or ""
            if tag == "a" and href.lower().split("?")[0].endswith(".pdf"):
                self.links.append(href)
    p = P(); p.feed(html)
    allp, want = [], []
    for h in p.links:
        u = urljoin(page_url, h)
        pu = urlparse(u)
        if pu.netloc.lower() != "www.ca5.uscourts.gov" or not pu.path.lower().startswith("/opinions/"):
            continue
        allp.append(u)
        if pu.path.lower().startswith(f"/opinions/{kind}/"):
            want.append(u)
    return allp, want


_CHECKPOINT_RETRY_AFTER = {}
_CHECKPOINT_WARNED = set()


def _checkpoint_rank(state):
    """Prefer the checkpoint with the furthest committed page/item and most URLs."""
    progress = state.get("next_item_id", state.get("next_page", 0))
    try:
        progress = int(progress or 0)
    except (TypeError, ValueError):
        progress = 0
    urls = state.get("urls", [])
    url_count = len(urls) if isinstance(urls, list) else 0
    return progress, url_count, int(bool(state.get("complete", False)))


def _load_state(path):
    """Load the furthest valid checkpoint, including a recovery file left by Windows.

    On Windows, antivirus/indexing/sync software can briefly prevent os.replace()
    from replacing an existing JSON file. In that case _save_state leaves a fully
    written .tmp (or .tmp.new) recovery file. It must be considered on restart.
    """
    if not path:
        return None
    path = Path(path)
    candidates = [path, Path(str(path) + ".tmp"), Path(str(path) + ".tmp.new")]
    valid = []
    for candidate in candidates:
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                valid.append(( _checkpoint_rank(data), data, candidate))
        except (OSError, ValueError):
            continue
    if not valid:
        return None
    valid.sort(key=lambda item: item[0])
    best = valid[-1]
    if best[2] != path:
        print(f"  checkpoint recovery: using newer saved progress from {best[2].name}")
    return best[1]


def _save_state(path, state):
    """Write a checkpoint safely, retaining a recoverable copy if Windows locks it."""
    if not path:
        return

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    recovery = Path(str(path) + ".tmp")
    staging = Path(str(path) + ".tmp.new")

    # Write and flush a complete staging file before touching either the current
    # checkpoint or its recovery copy.
    with staging.open("w", encoding="utf-8", newline="") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())

    # Refresh the recovery copy first. If the main JSON is locked, this file
    # remains a complete checkpoint that _load_state() can resume from.
    try:
        os.replace(staging, recovery)
        candidate = recovery
    except PermissionError:
        # Keep .tmp.new as the recovery copy if .tmp itself is locked.
        candidate = staging

    now = time.monotonic()
    retry_after = _CHECKPOINT_RETRY_AFTER.get(str(path), 0.0)
    if now < retry_after:
        return

    try:
        os.replace(candidate, path)
        _CHECKPOINT_RETRY_AFTER.pop(str(path), None)
        _CHECKPOINT_WARNED.discard(str(path))
    except PermissionError as exc:
        # Usually a transient Windows file lock (WinError 5/32). Don't stall the
        # crawl on every record; keep updating the recovery file and retry later.
        _CHECKPOINT_RETRY_AFTER[str(path)] = now + 5.0
        if str(path) not in _CHECKPOINT_WARNED:
            _CHECKPOINT_WARNED.add(str(path))
            print(
                f"WARNING: Windows could not replace checkpoint {path.name}: {exc}. "
                f"Progress is safely preserved in {candidate.name}; the script will retry.",
                file=sys.stderr,
            )


CA3_BASE = "https://www2.ca3.uscourts.gov/"
CA3_ARCHIVE = CA3_BASE + "opinarch/"
CA3_VILLANOVA = "https://digitalcommons.law.villanova.edu/"
CA3_END_MISSES = 30        # gaps of a few missing IDs inside the archive are normal; only a long run of misses means the end
CA3_RECENT_PRECEDENTIAL = CA3_BASE + "recentop/week/recprec.htm"


def ca3_page_text(html: str) -> str:
    """Convert a Villanova detail page to normalized text for metadata parsing."""
    from html.parser import HTMLParser

    class TextParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []

        def handle_data(self, data):
            if data and data.strip():
                self.parts.append(data.strip())

    parser = TextParser()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def ca3_is_withdrawn_archive_item(html: str) -> bool:
    """True when Villanova retains an item page but marks the paper withdrawn.

    Withdrawn entries have a title and docket number but omit the Filed Date and
    precedential-status fields. They are valid archive IDs, not parser failures
    or end-of-archive gaps, so discovery must checkpoint past them.
    """
    text = ca3_page_text(html)
    return bool(re.search(r"\bthis\s+(?:paper|item)\s+has\s+been\s+withdrawn\b", text, re.I))


_CA3_DATE = re.compile(r"\b(?:Filed\s+Date|Date\s+Filed|Decision\s+Date|Date\s+Decided)\s*:?\s*"
                       r"(?:(\d{1,2})[-/](\d{1,2})[-/](\d{4})|(\d{4})-(\d{1,2})-(\d{1,2})|([A-Z][a-z]+)\.?\s+\d{1,2},\s+(\d{4}))", re.I)


def ca3_parse_archive_item(html: str):
    """Return (filed_year, docket, status) from one Villanova archive item page, or None if the layout is not recognized.
    Tolerant of: 'Filed Date' / 'Date Filed', m-d-yyyy / m/d/yyyy / yyyy-mm-dd / 'January 5, 2022', 'Docket Number(s)', 'No.' prefixes."""
    text = ca3_page_text(html)

    m = _CA3_DATE.search(text)
    filed_year = None
    if m:
        filed_year = int(m.group(3) or m.group(4) or m.group(8))
    docket = None
    dm = re.search(r"\bDocket\s+Numbers?\b", text, re.I)
    if dm:
        docket = re.search(r"(\d{2})\s*-\s*(\d{1,5})", text[dm.end(): dm.end() + 80])
    status = re.search(r"\bPrecedential\s+or\s+Non-Precedential\s*:?\s*(Non-Precedential|Precedential)\b", text, re.I)

    if not (filed_year and docket and status):
        return None
    return filed_year, f"{docket.group(1)}-{docket.group(2)}", status.group(1).lower()


def ca3_page_missing(html: str) -> bool:
    """A 200-status 'not found' page (Digital Commons sometimes renders one instead of a 404)."""
    return bool(re.search(r"page (?:was )?not found|could not be found|no such (?:item|page)|does not exist|error 404", ca3_page_text(html)[:1500], re.I))


def ca3_official_url(docket: str) -> str:
    """Construct the court-hosted precedential PDF URL from docket YY-NNNN."""
    m = re.search(r"^(\d{2})-(\d{1,5})$", docket.strip())
    if not m:
        raise ValueError(f"Unrecognized CA3 docket number: {docket!r}")
    yy, number = m.groups()
    return f"{CA3_ARCHIVE}{yy}{number}p.pdf"


def _write_url_list(path: Path, urls):
    """Refresh the human-readable URL list; JSON remains the authoritative checkpoint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text("".join(u + "\n" for u in urls), encoding="utf-8")
    try:
        os.replace(tmp, path)
    except PermissionError as exc:
        # The URL list is a convenience export. Do not stop the scrape because
        # it is open in an editor; the full URL list is already in the JSON state.
        key = str(path)
        if key not in _CHECKPOINT_WARNED:
            _CHECKPOINT_WARNED.add(key)
            print(
                f"WARNING: could not update {path.name} (possibly open in another program): {exc}. "
                f"The authoritative JSON checkpoint still contains the URLs.",
                file=sys.stderr,
            )


def ca3_urls(session, year: int, delay=0.15, log=print, sleep=time.sleep, state_path=None,
             url_list_path=None, end_misses=CA3_END_MISSES, workers=8):
    """Discover one filing year from Villanova's archive index, but return CA3-hosted PDF URLs.

    The old implementation issued one request at a time while probing item IDs. This
    version keeps the same checkpoint format and ordering, but fetches a small batch
    concurrently. Results are COMMITTED to the checkpoint in item-ID order, so an
    interruption resumes from the first uncommitted ID. Requests that finished ahead
    of the checkpoint may be repeated after a restart; they are never treated as lost.

    `workers` controls concurrent metadata-page requests. `delay` is a pause between
    batches, not between individual records.
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import local
    import requests

    workers = max(1, int(workers))
    thread_state = local()

    state = _load_state(state_path)
    urls, seen = [], set()
    item_id, misses, complete = 1, 0, False

    if state and state.get("year") == year and state.get("source") == "villanova-ca3":
        old_urls = list(state.get("urls", []))
        # Earlier versions accidentally used /opnarch/ (missing the second "i").
        # Repair URLs already stored in checkpoints so the user does not have to
        # rescan the Villanova archive or discard previously discovered records.
        urls = [u.replace("/opnarch/", "/opinarch/") for u in old_urls]
        seen = set(urls)
        item_id = int(state.get("next_item_id", 1))
        misses = int(state.get("consecutive_misses", 0))
        complete = bool(state.get("complete", False))
        if complete:
            if urls != old_urls:
                state["urls"] = urls
                _save_state(state_path, state)
                log(f"  CA3 {year}: corrected old /opnarch/ URLs in the saved checkpoint")
            log(f"  CA3 {year}: archive listing already complete ({len(urls)} precedential URLs)")
            if url_list_path:
                _write_url_list(Path(url_list_path), urls)
            return urls
        log(f"  CA3 {year}: resuming archive discovery at item {item_id} ({len(urls)} URLs saved)")

    collection = f"{CA3_VILLANOVA}thirdcircuit_{year}/"
    skipped = list((state or {}).get("skipped", [])) if state and state.get("year") == year else []

    def save_state(is_complete=False):
        _save_state(state_path, {
            "source": "villanova-ca3",
            "year": year,
            "next_item_id": item_id,
            "consecutive_misses": misses,
            "skipped": skipped,
            "urls": urls,
            "complete": is_complete,
        })
        if url_list_path:
            _write_url_list(Path(url_list_path), urls)

    unparsed_path = Path(state_path).with_name("ca3_unparsed_items.txt") if state_path else None

    def fetch_item(record_id):
        # requests.Session is kept thread-local rather than shared between threads.
        if not hasattr(thread_state, "session"):
            thread_state.session = requests.Session()
            thread_state.session.headers.update(HEADERS)

        item_url = f"{collection}{record_id}/"
        try:
            r = thread_state.session.get(item_url, timeout=90)
            if r.status_code in (404, 410):
                return ("miss", None)
            if r.status_code in (403, 429) or r.status_code >= 500:
                return ("stop", f"HTTP {r.status_code} from {item_url}")
            r.raise_for_status()
            if ca3_page_missing(r.text):
                return ("miss", None)
            # Digital Commons retains some numbered archive pages after the paper is withdrawn; they omit the
            # Filed Date / status fields.  They are valid IDs, not gaps and not parse failures.
            if ca3_is_withdrawn_archive_item(r.text):
                return ("withdrawn", None)

            meta = ca3_parse_archive_item(r.text)
            if meta is not None:
                return ("ok", meta)

            final_url = getattr(r, "url", item_url).rstrip("/")
            if final_url == collection.rstrip("/"):
                return ("miss", None)
            return ("parse_error", (item_url, ca3_page_text(r.text)[:400]))
        except requests.RequestException as exc:
            return ("request_error", f"Request failed for {item_url}: {exc}")

    def note_skip(record_id, why):
        skipped.append(record_id)
        log(f"  CA3 {year}: SKIPPING item {record_id} ({why})")

    checked = 0
    active = workers
    refused_run = 0
    throttle_waits = (30, 90, 240)           # a temporary 403/429 usually means rate limiting: slow down and wait; never rotate identities
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while misses < end_misses:
            batch_ids = list(range(item_id, item_id + active))
            results = list(pool.map(fetch_item, batch_ids))
            tries = 0
            # whole batch refused/failed => throttling or a network blip: wait, then retry the SAME ids with fewer workers
            while all(k in ("stop", "request_error") for k, _ in results) and tries < len(throttle_waits) and len(batch_ids) > 1:
                wait = throttle_waits[tries]; tries += 1
                active = max(1, active // 2)
                log(f"  CA3 {year}: items {batch_ids[0]}-{batch_ids[-1]} refused/failed ({results[0][1]}); waiting {wait}s, then retrying with {active} worker(s)")
                sleep(wait)
                batch_ids = list(range(item_id, item_id + active))
                results = list(pool.map(fetch_item, batch_ids))
            if all(k in ("stop", "request_error") for k, _ in results):
                refused_run += len(results)
                if len(results) > 1 or refused_run >= 4:      # a lone refused item is item-specific (skipped below); a run of them means we are blocked
                    save_state(False)
                    raise ca6.Stop(f"{results[0][1]} -- still refused after {len(throttle_waits)} waits; progress saved, try again later")
            else:
                refused_run = 0
            for record_id, result in zip(batch_ids, results):
                kind, payload = result
                if kind in ("stop", "request_error"):
                    # only this ID fails while its neighbours load: retry it alone once, then skip it
                    sleep(5)
                    kind, payload = fetch_item(record_id)
                    if kind in ("stop", "request_error"):
                        note_skip(record_id, str(payload)[:90]); misses = 0
                        item_id = record_id + 1; checked += 1; save_state(False)
                        continue
                if kind == "parse_error":
                    page_url, snippet = payload
                    if unparsed_path:
                        with unparsed_path.open("a", encoding="utf-8") as fh:
                            fh.write(f"{record_id}\t{page_url}\t{snippet}\n")
                    note_skip(record_id, f"unrecognized page layout; saved to {unparsed_path.name if unparsed_path else 'log'}")
                    misses = 0
                elif kind == "miss":
                    misses += 1
                elif kind == "withdrawn":
                    misses = 0
                    log(f"  CA3 {year}: skipping withdrawn archive item {record_id}")
                else:
                    filed_year, docket, status = payload
                    misses = 0
                    if filed_year == year and status == "precedential":
                        url = ca3_official_url(docket)
                        if url not in seen:
                            seen.add(url)
                            urls.append(url)
                            log(f"  CA3 {year}: precedential {docket} -> {url}")

                item_id = record_id + 1
                checked += 1
                save_state(False)

                if checked % 100 == 0:
                    log(f"  CA3 {year}: checked archive item {record_id}; {len(urls)} published URLs found")

                if misses >= end_misses:
                    break

            if misses < end_misses and delay > 0:
                sleep(delay)

    save_state(True)
    log(f"  CA3 {year}: archive discovery complete; checked {checked} new records; {len(urls)} precedential PDFs")
    return urls


def ca3_recent_urls(session, year: int, log=print):
    """Supplement the monthly Villanova index with the court's official last-30-days list."""
    from html.parser import HTMLParser
    class RecentParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.text_so_far = ""
            self.links = []

        def handle_data(self, data):
            if data:
                self.text_so_far += data + " "

        def handle_starttag(self, tag, attrs):
            if tag != "a":
                return
            href = dict(attrs).get("href") or ""
            # Normalize relative links to the court's canonical archive root.
            filename = href.rstrip("/").split("/")[-1].split("?")[0]
            if not re.fullmatch(r"\d+p\.pdf", filename, re.I):
                return
            url = CA3_ARCHIVE + filename
            # The official recent-opinions page places "Filed MM/DD/YYYY" before
            # the linked case name. Use the nearest preceding date for this anchor.
            prior = self.text_so_far[-500:]
            dates = list(re.finditer(r"\bFiled\s+(\d{1,2})/(\d{1,2})/(\d{4})\b", prior, re.I))
            if dates and int(dates[-1].group(3)) == year:
                self.links.append(url)

    r = session.get(CA3_RECENT_PRECEDENTIAL, headers=HEADERS, timeout=90)
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise ca6.Stop(f"HTTP {r.status_code} from the CA3 recent-precedential page; stopping without retrying")
    r.raise_for_status()
    parser = RecentParser()
    parser.feed(r.text)
    urls = list(dict.fromkeys(parser.links))
    if urls:
        log(f"  CA3 official recent-opinions page: {len(urls)} additional {year} PDFs")
    return urls


def ca5_urls(session, year: int, kind: str = "pub", delay=1.0, log=print, sleep=time.sleep, state_path=None):
    """One year of 5th Circuit PDFs from the court's own opinion search:
    https://www.ca5.uscourts.gov/opinions?from=YYYY-MM-01&to=YYYY-MM-31&type=pub&page=N&pageSize=50 , published only by default.
    The year is read ONE MONTH AT A TIME: a whole-year query was seen to stop early (2013 listed 18 of ~300 published opinions),
    and the court's own `type=pub` filter keeps the lists short.  A month ends at its first short or repeated page."""
    import calendar
    out, seen, month, page, size = [], set(), 1, 1, 50
    st = _load_state(state_path)
    if st and st.get("year") == year and st.get("kind") == kind and st.get("mode") == "monthly":       # resume from the saved month / page
        out, month, page = list(st["urls"]), int(st["month"]), int(st["next_page"])
        seen = set(out)
        if st.get("complete"):
            log(f"  CA5 {year}: listing already complete in checkpoint ({len(out)} {kind} URLs); use --refresh to re-scan")
            return out
        log(f"  CA5 {year}: resuming at month {month}, page {page} ({len(out)} URLs already collected)")
    while month <= 12:
        last_day = calendar.monthrange(year, month)[1]
        params = {"from": f"{year}-{month:02d}-01", "to": f"{year}-{month:02d}-{last_day}", "type": kind, "group": "flat", "page": page, "pageSize": size}
        r = session.get(CA5_SEARCH, params=params, headers=HEADERS, timeout=90)
        if r.status_code in (403, 429) or r.status_code >= 500:
            raise ca6.Stop(f"HTTP {r.status_code} from the opinion search: the site is refusing/limiting us; not retrying")
        r.raise_for_status()
        allp, want = ca5_search_page_links(r.text, getattr(r, "url", CA5_SEARCH), kind)
        new = [u for u in want if u not in seen]
        seen.update(new); out.extend(new)
        log(f"  CA5 {year}-{month:02d} page {page}: {len(allp)} opinion PDFs, {len(new)} new {kind}, {len(out)} total {kind}")
        end_of_month = len(allp) < size or not (set(allp) - seen - set(new)) and not new       # short page, or nothing new on it
        if end_of_month:
            month, page = month + 1, 1
        else:
            page += 1
        _save_state(state_path, {"year": year, "kind": kind, "mode": "monthly", "month": min(month, 12), "next_page": page, "urls": out, "complete": month > 12})
        if month <= 12:
            sleep(delay)
    return out


def ca5_docket_urls(dockets, kind: str = "pub"):
    """Candidate PDF URLs for docket numbers like '22-20109': <YY>-<NNNNN>-CV0 / CR0 (original) and CV1 / CR1 (revised after rehearing).
    The folder year is the YEAR THE APPEAL WAS DOCKETED (21-30705-CV1.pdf sits under /pub/21/ even if decided in 2022)."""
    for d in dockets:
        m = re.search(r"(\d{2})-(\d{4,6})", d)
        if not m:
            continue
        yy, n = m.groups()
        yield [f"{CA5_BASE}opinions/{kind}/{yy}/{yy}-{n}-{t}{r}.pdf" for r in (0, 1) for t in ("CV", "CR")]


def fetch_ca5_dockets(dockets, out: Path, session, delay=1.0, kind="pub", sleep=time.sleep, log=print):
    """Download exactly the listed dockets: tries CV0, CR0, CV1, CR1 per docket (first hit wins; CV1/CR1 only if the original is missing)."""
    out.mkdir(parents=True, exist_ok=True)
    saved = missing = skipped = 0
    for cands in ca5_docket_urls(dockets, kind):
        stem = cands[0].rsplit("/", 1)[1].rsplit("-", 1)[0]
        if any((out / (stem + f"-{t}{r}.pdf")).exists() for r in (0, 1) for t in ("CV", "CR")):
            skipped += 1
            continue
        hit = False
        for u in cands:
            sleep(delay)
            data = ca6.get_pdf(session, u)
            if data:
                (out / u.rsplit("/", 1)[1]).write_bytes(data); saved += 1; hit = True
                break
        if not hit:
            missing += 1
        if (saved + missing) % 25 == 0 and (saved + missing):
            log(f"  {saved} saved, {missing} not found, {skipped} already there")
    log(f"done: {saved} saved, {missing} dockets not found under {kind}, {skipped} already present")
    return saved


def ca9_urls(export_files, year: int, session=None):
    recs = []
    for f in export_files:
        if str(f).startswith(("http://", "https://")):
            r = session.get(f, headers=HEADERS, timeout=300)
            r.raise_for_status()
            recs += read_records(r.content, name=str(f))
        else:
            recs += read_records(f)
    urls = []
    for r in recs:
        fn = record_file(r)
        if fn and record_year(r) == year:
            urls.append(CA9_CDN + str(fn).lstrip("/"))
    return recs, list(dict.fromkeys(urls))


def fetch_export_url(session, url: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / url.rsplit("/", 1)[-1]
    if not path.exists():
        resp = session.get(url, headers=HEADERS, timeout=600)
        resp.raise_for_status()
        path.write_bytes(resp.content)
    return path


def ca9_export_files(session, kinds, dest: Path, sleep=time.sleep, log=print):
    """List the public bucket and download opinions-N.gz / memoranda-N.gz (cached in cN/export/)."""
    r = session.get(CA9_BUCKET, headers=HEADERS, timeout=60)
    r.raise_for_status()
    keys = [k for k in re.findall(r"<Key>([^<]+)</Key>", r.text) if re.fullmatch(rf"(?:{'|'.join(kinds)})-\d+\.gz", k)]
    dest.mkdir(parents=True, exist_ok=True)
    files = []
    for k in keys:
        path = dest / k
        if not path.exists():
            sleep(1.0)
            resp = session.get(CA9_BUCKET + k, headers=HEADERS, timeout=600)
            resp.raise_for_status()
            path.write_bytes(resp.content)
            log(f"  downloaded {k} ({len(resp.content) / 1e6:.1f} MB)")
        files.append(path)
    return files


_STATE = {"stopped": False}


def parse_years(spec: str):
    """'2022' | '2019-2023' | '2019,2021,2023-2024' -> sorted list of years (a range may also be written 2019:2023)."""
    ys = set()
    for part in re.split(r"[,\s]+", spec.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{4})\s*[-:\u2013]\s*(\d{4})", part)
        if m:
            lo, hi = sorted((int(m.group(1)), int(m.group(2))))
            ys.update(range(lo, hi + 1))
        elif re.fullmatch(r"\d{4}", part):
            ys.add(int(part))
        else:
            raise SystemExit(f"can't read year spec {part!r}: use 2022, 2019-2023 or 2019,2021,2023")
    return sorted(ys)


def main():
    """python fetch_opinions.py 11 2019-2023 [options]: runs the single-year fetch for each year in turn; stops everything if the court refuses us."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("court")
    pre.add_argument("year")
    pa, rest = pre.parse_known_args()
    if pa.court in ("-h", "--help"):
        return main_one()
    years = parse_years(pa.year)
    if len(years) == 1:
        sys.argv = [sys.argv[0], pa.court, str(years[0])] + rest
        return main_one()
    print(f"circuit {pa.court}: fetching {len(years)} years ({years[0]}-{years[-1]})")
    for y in years:
        print(f"\n===== circuit {pa.court}, {y} =====")
        sys.argv = [sys.argv[0], pa.court, str(y)] + rest
        try:
            main_one()
        except SystemExit as e:
            if e.code not in (None, 0):
                print(f"year {y}: {e.code}")
        if _STATE["stopped"]:
            print(f"\nStopped at {y}: the court refused or rate-limited us. Wait, then re-run the same command; the checkpoints let it resume.")
            break


def main_one():
    ap = argparse.ArgumentParser()
    ap.add_argument("court", help="circuit number, e.g. 9")
    ap.add_argument("year", type=int)   # main() splits a range into single years
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--export", nargs="*", help="(9th) export .gz files, local paths or URLs (default: download them from the bucket)")
    ap.add_argument("--kinds", default="opinions", help="(9th) comma list of export kinds to use: opinions, memoranda")
    ap.add_argument("--dockets-file", help="(5th) text file of docket numbers 'YY-NNNNN', one per line (make it with bulk_extract.py --list-dockets); tries CV0/CR0/CV1/CR1 for each")
    ap.add_argument("--docket-year", type=int, help="(5th, with --dockets-file) keep only dockets numbered YY-xxxxx")
    ap.add_argument("--refresh", action="store_true", help="(3rd/5th) ignore the saved URL-list checkpoint and rescan the archive")
    ap.add_argument("--ca2-param", action="append", metavar="NAME=VALUE", help="(2nd) override/add a search-form field if auto-detection picks the wrong one (repeatable)")
    ap.add_argument("--ca7-param", action="append", metavar="NAME=VALUE", help="(7th) override/add a search-form field if auto-detection picks the wrong one (repeatable)")
    ap.add_argument("--all-kinds", action="store_true", help="(4th/10th) keep unpublished opinions too (default: only those whose page 1 says PUBLISH); (11th) include rehearing (.reh) opinions")
    ap.add_argument("--urls", help="text file with one PDF URL per line (any court)")
    ap.add_argument("--govinfo", action="store_true", help="any court: use GovInfo (sitemap + PDFs, page-1 published check) instead of the court's own site; a backup when the court blocks us")
    ap.add_argument("--ca4-enumerate", type=int, default=0, metavar="N", help="(4th) ignore GovInfo and try every docket 1..N of the year on the court's site (e.g. 9999); for years before ~2008")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--max-misses", type=int, default=40)
    ap.add_argument("--ca3-workers", type=int, default=8, help="(3rd) concurrent Villanova metadata requests; default 8")
    ap.add_argument("--ca3-index-delay", type=float, default=0.15, help="(3rd) pause between metadata batches, in seconds")
    a = ap.parse_args()
    import requests
    s = requests.Session()
    out = BASE_DIR / f"c{a.court}" / str(a.year) / "opinions"

    if a.urls:
        urls = [u.strip() for u in Path(a.urls).read_text().splitlines() if u.strip().startswith("http")]
        try:
            download_urls(urls, out, s, a.delay)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        return

    if a.govinfo:
        import fetch_govinfo as gi
        try:
            if a.probe:
                pk = gi.packages(s, a.court, a.year, a.delay)
                print(f"GovInfo sitemap for {gi.court_code(a.court)} {a.year}: {len(pk)} packages")
                for p_ in pk[:5]:
                    print("  ", gi.PDF.format(pkg=p_))
                return
            gi.fetch_year(s, a.court, a.year, out, a.delay, keep_all=a.all_kinds)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- run the same command again; kept and rejected PDFs are remembered")
        return

    if a.court == "6":
        import sys
        sys.argv = ["fetch_ca6.py", str(a.year)] + (["--probe"] if a.probe else []) + ["--delay", str(max(a.delay, 1.5)), "--max-misses", str(a.max_misses)] + (["--all-kinds"] if a.all_kinds else [])
        ca6.main()
        return

    if a.court == "5":
        # PUBLISHED opinions only (the court's /opinions/pub/YY/ directory); --kinds unpub would add the unpublished ones
        kind = "unpub" if "unpub" in a.kinds else "pub"
        try:
            if a.dockets_file:
                dks = [l.strip() for l in Path(a.dockets_file).read_text().splitlines() if l.strip()]
                if a.docket_year:                      # only dockets numbered in a given year, e.g. --docket-year 22 -> 22-xxxxx
                    dks = [d for d in dks if d.startswith(f"{a.docket_year:02d}-")]
                print(f"{len(dks)} dockets to try")
                if a.probe:
                    for c in list(ca5_docket_urls(dks[:3], kind)):
                        print("  e.g.", c[0])
                    return
                fetch_ca5_dockets(dks, out, s, a.delay, kind)
                return
            state = out.parent / f".ca5_{kind}_urls.json"
            if a.refresh:
                for pth in (state, Path(str(state) + ".tmp"), Path(str(state) + ".tmp.new")):
                    if pth.exists():
                        pth.unlink()
            urls = ca5_urls(s, a.year, kind, delay=max(a.delay, 1.0), state_path=state)
            print(f"{len(urls)} {kind} opinion PDFs listed for {a.year}")
            if a.probe:
                for u in urls[:10]:
                    print("  ", u)
                if not urls:
                    print("  (nothing parsed: save the listing page from your browser as HTML and run  python links_from_html.py page.html --out urls.txt  then  fetch_opinions.py 5 YEAR --urls urls.txt)")
                return
            download_urls(urls, out, s, a.delay)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "3":
        state = out.parent / ".ca3_villanova_urls.json"
        url_list = out.parent / "ca3_published_urls.txt"
        if a.refresh:
            for base in (state, url_list):
                for pth in (base, Path(str(base) + ".tmp"), Path(str(base) + ".tmp.new")):
                    if pth.exists():
                        pth.unlink()
        try:
            urls = ca3_urls(
                s,
                a.year,
                delay=max(a.ca3_index_delay, 0.0),
                state_path=state,
                url_list_path=url_list,
                workers=max(a.ca3_workers, 1),
            )
            # Villanova updates monthly; supplement it with the court's own recent
            # precedential list so the current-year run can include very recent filings.
            for recent_url in ca3_recent_urls(s, a.year):
                if recent_url not in urls:
                    urls.append(recent_url)
            state_data = _load_state(state) or {}
            state_data["urls"] = urls
            _save_state(state, state_data)
            _write_url_list(url_list, urls)
            print(f"{len(urls)} precedential CA3 opinion PDFs listed for filing year {a.year}")
            print(f"URL checkpoint: {url_list}")
            if a.probe:
                for u in urls[:20]:
                    print("  ", u)
                if not urls:
                    print("  (no precedential entries were found; check the archive listing/checkpoint)")
                return
            download_urls(urls, out, s, max(a.delay, 1.0), basename_only=True)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- URL discovery is checkpointed; downloaded PDFs already on disk will be skipped on restart")
        return

    if a.court == "10":
        import fetch_ca10 as f10
        state = out.parent / ".ca10_urls.json"
        if a.refresh:
            for pth in (state, Path(str(state) + ".tmp"), Path(str(state) + ".tmp.new")):
                if pth.exists():
                    pth.unlink()
        try:
            if a.probe:
                r = s.get(f10.CA10_LIST, params={"page": 0}, headers=HEADERS, timeout=60)
                ents = f10.ca10_parse_page(r.text)
                print(f"listing page: HTTP {r.status_code}, {len(ents)} opinion PDFs parsed")
                for u, d in ents[:5]:
                    print("  ", d, u)
                return
            urls = f10.ca10_urls(s, a.year, max(a.delay, 1.0), state_path=state)
            print(f"{len(urls)} candidate PDFs for {a.year}; keeping only published ones")
            f10.download_published(urls, out, s, "10", a.delay, namer=lambda u: "ca10_" + u.rsplit("/", 1)[-1], keep_all=a.all_kinds)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "4" and not a.govinfo:
        import fetch_ca4 as f4
        try:
            if a.probe:
                from fetch_govinfo import packages
                pk = packages(s, "4", a.year, a.delay)
                print(f"GovInfo sitemap: {len(pk)} 4th Cir. packages for {a.year}")
                for p_ in pk[:5]:
                    d = f4.docket_of(p_)
                    print("  ", p_, "->", f4.court_url(*d) if d else "?")
                if not pk:
                    print("  (none: GovInfo starts ~2008; for earlier years use --ca4-enumerate 9999)")
                return
            f4.fetch_year(s, a.year, out, max(a.delay, 1.0), enumerate_to=a.ca4_enumerate)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- run the same command again; kept and rejected URLs are remembered")
        return

    if a.court == "2" and not a.govinfo:
        import fetch_ca10 as f10
        import fetch_ca2 as f2
        state = out.parent / ".ca2_urls.json"
        if a.refresh and state.exists():
            state.unlink()
        ov = dict(kv.split("=", 1) for kv in (a.ca2_param or []) if "=" in kv)
        try:
            if a.probe:
                import datetime as _dt
                form, form_html = f2.get_form(s)
                Path("ca2_form.html").write_text(form_html, encoding="utf-8")
                if not form:
                    print("no <form> found on decisions.html -- saved ca2_form.html; send me its first ~150 lines")
                    return
                print(f"form: {form['method']} {form['action']}\n  fields: {form['fields']}\n  radios: {form['radios']}")
                w, rr = f2.find_variant(s, form, _dt.date(a.year, 1, 3), _dt.date(a.year, 1, 31), ov)
                rows = f2.parse_rows(rr.text)
                Path("ca2_probe.html").write_text(rr.text, encoding="utf-8")
                print(f"{'worked with ' + str({k: v for k, v in (w or {}).items()}) if w else 'NO variant returned rows'}; last response: HTTP {rr.status_code}, final URL {rr.url}, {len(rows)} rows")
                for r in rows[:6]:
                    print("  ", r["date"], r["docket"], r["type"], r["caption"][:50], r["url"])
                if not rows:
                    print("--- response text (first 700 chars) ---")
                    print(f2._text(rr.text)[:700])
                    print("--- control test: does the server answer a preset (no custom dates)? ---")
                    for preset in ("year", "90"):
                        r2, _ = f2.search(s, form, _dt.date(a.year, 1, 3), _dt.date(a.year, 1, 31), {"datePreset": preset, "StartDate": "", "EndDate": ""})
                        got = f2.parse_rows(r2.text)
                        print(f"  datePreset={preset}: {len(got)} rows" + (f", e.g. {got[0]['date']} {got[0]['docket']} {got[0]['type']}" if got else " | " + f2._text(r2.text)[:150]))
                    print("posted for the custom search:", f2.LAST_POST)
                    print("saved ca2_probe.html. If presets work but custom does not, the site's script (updateDateFilter2) fills a hidden date filter; please send the POST form data from your browser (F12 > Network > dtisapi6.dll > Payload) for a custom-date search")
                return
            rows = f2.ca2_rows(s, a.year, max(a.delay, 1.0), state_path=state, overrides=ov, pages_dir=out.parent / "ca2_pages")
            print(f"{len(rows)} CA2 opinions found for {a.year}")
            f10.download_published([r["url"] for r in rows], out, s, "2", a.delay, namer=f2.ca2_name, keep_all=True)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "1" and not a.govinfo:
        import fetch_ca10 as f10
        import fetch_ca1 as f1
        state = out.parent / ".ca1_urls.json"
        if a.refresh and state.exists():
            state.unlink()
        try:
            if a.probe:
                rr = s.get(f1.CA1_INDEX, params=f1.index_params(a.year), headers=HEADERS, timeout=60)
                rows = f1.parse_rows(rr.text)
                Path("ca1_probe.html").write_text(rr.text, encoding="utf-8")
                print(f"index page 1 for {a.year}: HTTP {rr.status_code}, {len(rr.text)} bytes, {len(rows)} opinion links parsed")
                for r in rows[:6]:
                    print("  ", r["date"], r["docket"], r["kind"], r["title"][:50], "|", r["district"][:30], r["url"])
                if not rows:
                    print("nothing parsed -- the raw page was saved as ca1_probe.html; send me its first ~100 lines")
                return
            rows = f1.ca1_urls(s, a.year, max(a.delay, 1.0), state_path=state)
            print(f"{len(rows)} CA1 opinions found for {a.year}")
            f10.download_published([r["url"] for r in rows], out, s, "1", a.delay, namer=f1.ca1_name, keep_all=True)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court.lower() in ("dc", "d.c.") and not a.govinfo:
        import fetch_ca10 as f10
        import fetch_cadc as fd
        state = out.parent / ".cadc_urls.json"
        if a.refresh and state.exists():
            state.unlink()
        try:
            if a.probe:
                rr = fd.fetch_month(s, a.year, 1)
                rows = fd.parse_rows(rr.text)
                Path("cadc_probe.html").write_text(rr.text, encoding="utf-8")
                print(f"January {a.year}: HTTP {rr.status_code}, {len(rr.text)} bytes, {len(rows)} entries, {len(fd.choose(rows))} after dropping orders/duplicates")
                for r in rows[:6]:
                    print("  ", r["date"], r["docket"], r["note"] or "-", r["caption"][:40], r["url"])
                if not rows:
                    print("nothing parsed -- saved cadc_probe.html; send me its first ~100 lines")
                return
            rows = fd.cadc_urls(s, a.year, max(a.delay, 1.0), state_path=state)
            print(f"{len(rows)} D.C. Circuit opinions found for {a.year}")
            f10.download_published([r["url"] for r in rows], out, s, "dc", a.delay, namer=fd.cadc_name, keep_all=True)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "8" and not a.govinfo:
        import fetch_ca10 as f10
        import fetch_ca8 as f8
        state = out.parent / ".ca8_urls.json"
        if a.refresh and state.exists():
            state.unlink()
        try:
            if a.probe:
                rr, how = f8.fetch_month(s, a.year, 1)
                rows = f8.parse_rows(rr.text)
                Path("ca8_probe.html").write_text(rr.text, encoding="utf-8")
                print(f"January {a.year}: {how} {f8.CA8_CGI} -> HTTP {rr.status_code}, {len(rr.text)} bytes, {len(rows)} opinion links parsed")
                for r in rows[:6]:
                    print("  ", r["docket"], r["kind"], r["url"], "|", r["title"][:60])
                if not rows:
                    print("--- response text (first 600 chars) ---")
                    print(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", rr.text))[:600])
                    print("saved ca8_probe.html; send me its first ~100 lines")
                return
            rows = f8.ca8_urls(s, a.year, max(a.delay, 1.0), state_path=state, keep_all=a.all_kinds)
            print(f"{len(rows)} CA8 opinions found for {a.year}")
            f10.download_published([r["url"] for r in rows], out, s, "8", a.delay, namer=f8.ca8_name, keep_all=True)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "7" and not a.govinfo:
        import fetch_ca10 as f10
        import fetch_ca7 as f7
        state = out.parent / ".ca7_urls.json"
        if a.refresh and state.exists():
            state.unlink()
        ov = dict(kv.split("=", 1) for kv in (a.ca7_param or []) if "=" in kv)
        try:
            if a.probe:
                import datetime as _dt
                params = f7.search_params(_dt.date(a.year, 1, 3), _dt.date(a.year, 1, 12), not a.all_kinds, ov)
                rr = s.get(f7.CA7_SEARCH, params=params, headers=HEADERS, timeout=60)
                rows = f7.parse_rows(rr.text)
                Path("ca7_probe.html").write_text(rr.text, encoding="utf-8")
                print(f"test search Jan 3-12 {a.year}: HTTP {rr.status_code}, {len(rr.text)} bytes, {rr.text.count('Path=')} 'Path=' tokens, {len(rows)} opinion links parsed")
                for r in rows[:6]:
                    print("  ", r["date"], r["docket"], r["note"] or "-", r["url"])
                if not rows:
                    print("nothing parsed -- the raw page was saved as ca7_probe.html; send me its first ~100 lines")
                return
            urls = f7.ca7_urls(s, a.year, max(a.delay, 1.0), state_path=state, overrides=ov, ops_only=not a.all_kinds)
            print(f"{len(urls)} CA7 opinions found for {a.year}")
            f7.write_roles(urls, out.parent / "ca7_roles.csv", (f10._load(state) or {}).get("notes"))        # judge + role from the court's index, for crosscheck_ca7.py
            f10.download_published(urls, out, s, "7", a.delay, namer=f7.ca7_name, keep_all=a.all_kinds)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "11":
        import fetch_ca10 as f10
        import fetch_ca11 as f11
        state = out.parent / ".ca11_urls.json"
        if a.refresh:
            for pth in (state, Path(str(state) + ".tmp")):
                if pth.exists():
                    pth.unlink()
        try:
            if a.probe:
                r = s.get(f11.CA11_LIST, params={"begin": 0, "num": 1, "numBegin": 1}, headers=HEADERS, timeout=60)
                ents = f11.ca11_parse_page(r.text, a.all_kinds)
                print(f"listing page: HTTP {r.status_code}, {len(ents)} opinion PDFs parsed")
                for u, d in ents[:5]:
                    print("  ", d, u)
                return
            urls = f11.ca11_urls(s, a.year, max(a.delay, 1.0), state_path=state, include_rehearing=a.all_kinds)
            print(f"{len(urls)} published CA11 opinions filed in {a.year}")
            f10.download_published(urls, out, s, "11", a.delay, namer=f11.ca11_name, keep_all=True)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        except KeyboardInterrupt:
            print("\ninterrupted -- progress is saved; run the same command again to continue")
        return

    if a.court == "9":
        if a.probe:
            r = s.get(CA9_BUCKET, headers=HEADERS, timeout=60)
            print("bucket listing:", r.status_code, r.headers.get("Content-Type"))
            keys = re.findall(r"<Key>([^<]+)</Key>", r.text)
            for k in keys[:60]:
                print("  ", CA9_BUCKET + k)
            if not keys:
                print("  (no listing available -- see https://cdn.ca9.uscourts.gov/assets/Public-Data.pdf for the file names)")
            files = a.export or []
            if not files and keys:
                kinds = a.kinds.split(",")
                wanted = [k for k in keys if re.fullmatch(rf"(?:{'|'.join(kinds)})-\d+\.gz", k)][:1]
                files = ca9_export_files(s, [w.split("-")[0] for w in wanted] or kinds, out.parent.parent / "export")[:1]
                print(f"\n(probe downloads one export file to look inside: {files[0] if files else '-'})")
            for f in files:
                if str(f).startswith("http"):
                    f = fetch_export_url(s, str(f), out.parent.parent / "export")
                recs = read_records(f)
                print(f"\n{f}: {len(recs)} records; fields: {sorted(recs[0].keys()) if recs else '-'}")
                for rec in recs[:3]:
                    print("   ", {k: (str(v)[:70]) for k, v in rec.items()})
                years = {}
                for rec in recs:
                    years[record_year(rec)] = years.get(record_year(rec), 0) + 1
                print("   records per year:", dict(sorted(years.items(), key=lambda x: str(x[0]))))
            return
        files = a.export or ca9_export_files(s, a.kinds.split(","), out.parent.parent / "export")
        if not files:
            raise SystemExit("no export files found/downloaded (try --probe)")
        recs, urls = ca9_urls(files, a.year, s)
        print(f"{len(recs)} records read, {len(urls)} PDFs for {a.year}")
        try:
            download_urls(urls, out, s, a.delay)
        except ca6.Stop as e:
            print("\nSTOPPED:", e); _STATE["stopped"] = True
        return

    raise SystemExit(f"no built-in source for circuit {a.court}. Options: --urls urls.txt, bulk_extract.py (CourtListener bulk files), or put PDFs in {out}")


if __name__ == "__main__":
    main()

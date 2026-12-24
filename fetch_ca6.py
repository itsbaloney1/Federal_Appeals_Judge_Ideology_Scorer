"""
fetch_ca6.py -- download Sixth Circuit opinion PDFs straight from the court's own site (no API, no Justia).

    python fetch_ca6.py 2022 --probe          # FIRST: tries a few URLs, prints what the server says, saves nothing
    python fetch_ca6.py 2022                  # published ('p') opinions only; add --all-kinds for 'n' too. Downloads to c6/2022/opinions/  (resumable: rerun to continue)

UNVERIFIED: I could not reach the court's site from my sandbox.  The URL pattern below is the one I know the court to use
(https://www.opn.ca6.uscourts.gov/opinions.pdf/22a0123p-06.pdf : year, 'a', 4-digit sequence number, p = published or
n = not recommended for publication, '-06').  If --probe shows 404s for everything, or 403s, STOP and use bulk_extract.py
or put PDFs into the folder by hand -- the rest of the project only needs PDFs (or .txt) in c6/2022/opinions/.
The script is deliberately gentle: 1 request every --delay seconds, and it stops (instead of retrying) on 403/429/5xx.
"""
import argparse
import time
from pathlib import Path

URL = "https://www.opn.ca6.uscourts.gov/opinions.pdf/{yy}a{n:04d}{kind}-06.pdf"
HEADERS = {"User-Agent": "circuit-opinion-research/1.0 (personal research; polite 1 req/1.5 s)"}


class Stop(Exception):
    pass


def get_pdf(session, url: str):
    """-> bytes | None (None = no such opinion).  Raises Stop on anything that looks like blocking / trouble."""
    import requests
    r = None
    for attempt, wait in enumerate((0, 10, 30, 90)):          # a dropped connection / timeout is retried with growing pauses (not a block)
        if wait:
            time.sleep(wait)
        try:
            r = session.get(url, headers=HEADERS, timeout=60)
            break
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            err = e
    if r is None:
        raise Stop(f"connection kept failing for {url} ({type(err).__name__}); stopping -- re-run the same command to resume")
    if r.status_code == 404:
        return None
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise Stop(f"HTTP {r.status_code} for {url} -- the site is refusing/limiting us; not retrying")
    r.raise_for_status()
    return pdf_payload(r.content)


def pdf_payload(content: bytes):
    """The PDF bytes, or None if the response is not a PDF.  Some servers (7th Cir.) put a one-line text header before the PDF
    ("Cas:16-3641:Typ:cv:Dat:01/02/2018:Jud:Sykes:Doc:FinalOpinion:...:Cap:<caption>\\n%PDF-1.5"); anything before %PDF in the first 2 KB is dropped."""
    i = content[:2048].find(b"%PDF")
    return content[i:] if i >= 0 else None


def fetch_year(year: int, out: Path, session, delay=1.5, max_misses=40, sleep=time.sleep, log=print, kinds="p"):
    """kinds="p": published opinions only (the default); "pn": also the not-recommended-for-publication ones.
    With "p" only, a long run of unpublished numbers looks like missing ones, so the stop threshold is 4x max_misses."""
    out.mkdir(parents=True, exist_ok=True)
    if kinds == "p":
        max_misses *= 4
    yy = f"{year % 100:02d}"
    misses, saved, n = 0, 0, 0
    while misses < max_misses:
        n += 1
        existing = [out / f"{yy}a{n:04d}{k}-06.pdf" for k in kinds]
        if any(p.exists() for p in existing):
            misses = 0
            continue
        found = False
        for kind in kinds:
            sleep(delay)
            data = get_pdf(session, URL.format(yy=yy, n=n, kind=kind))
            if data:
                (out / f"{yy}a{n:04d}{kind}-06.pdf").write_bytes(data)
                saved += 1
                found = True
                break
        misses = 0 if found else misses + 1
        if n % 25 == 0:
            log(f"  reached #{n}: {saved} saved")
    log(f"done: {saved} new PDFs; stopped after {max_misses} consecutive missing numbers (last number tried {n})")
    return saved


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("year", type=int)
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--max-misses", type=int, default=40)
    ap.add_argument("--all-kinds", action="store_true", help="also fetch not-recommended-for-publication opinions (default: published 'p' only)")
    a = ap.parse_args()
    kinds = "pn" if a.all_kinds else "p"
    import requests
    s = requests.Session()
    yy = f"{a.year % 100:02d}"
    if a.probe:
        for n in (1, 2, 3):
            for kind in kinds:
                url = URL.format(yy=yy, n=n, kind=kind)
                r = s.get(url, headers=HEADERS, timeout=60)
                print(r.status_code, r.headers.get("Content-Type"), len(r.content), url)
                time.sleep(a.delay)
        print("\n200 + application/pdf on at least one line = the pattern works.")
        return
    try:
        fetch_year(a.year, Path(__file__).resolve().parent / "c6" / str(a.year) / "opinions", s, a.delay, a.max_misses, kinds=kinds)
    except Stop as e:
        print("\nSTOPPED:", e)


if __name__ == "__main__":
    main()

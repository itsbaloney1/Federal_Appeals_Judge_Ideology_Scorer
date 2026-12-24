"""
links_from_html.py -- collect PDF links from a court's opinion LISTING pages, for  fetch_opinions.py --urls  (works for any court).

    1. In your browser open the circuit's opinions page, search/filter to the year you want, and use File > Save Page As (HTML)
       for each results page.   (Or pass the page URLs directly -- one request each.)
    2. python links_from_html.py page1.html page2.html --base https://www.ca3.uscourts.gov/ --match 2022 --out urls_ca3_2022.txt
    3. python fetch_opinions.py 3 2022 --urls urls_ca3_2022.txt

--base   used to turn relative links into full URLs.
--match  optional regex a link must match (e.g. a year, or "opinions").   --exclude  optional regex to drop links.
"""
import argparse
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            h = dict(attrs).get("href")
            if h:
                self.hrefs.append(h.strip())


def pdf_links(html: str, base: str = "", match: str = "", exclude: str = ""):
    p = Links()
    p.feed(html)
    out = []
    for h in p.hrefs:
        if not re.search(r"\.pdf(?:$|[?#])", h, re.I):
            continue
        url = urljoin(base, h)
        if match and not re.search(match, url):
            continue
        if exclude and re.search(exclude, url):
            continue
        out.append(url)
    return list(dict.fromkeys(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pages", nargs="+", help="saved .html files or page URLs")
    ap.add_argument("--base", default="")
    ap.add_argument("--match", default="")
    ap.add_argument("--exclude", default="")
    ap.add_argument("--out", default="urls.txt")
    a = ap.parse_args()
    urls = []
    for pg in a.pages:
        if pg.startswith("http"):
            import requests
            r = requests.get(pg, headers={"User-Agent": "circuit-opinion-research/1.0"}, timeout=60)
            if r.status_code != 200:
                print(f"{pg}: HTTP {r.status_code}", file=sys.stderr)
                continue
            html, base = r.text, a.base or pg
        else:
            html, base = Path(pg).read_text(encoding="utf-8", errors="replace"), a.base
        found = pdf_links(html, base, a.match, a.exclude)
        print(f"{pg}: {len(found)} PDF links")
        urls += found
    urls = list(dict.fromkeys(urls))
    Path(a.out).write_text("\n".join(urls) + "\n", encoding="utf-8")
    print(f"wrote {len(urls)} URLs -> {a.out}")


if __name__ == "__main__":
    main()

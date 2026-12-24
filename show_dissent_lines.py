"""
show_dissent_lines.py -- see why a dissent was (not) found: prints every line mentioning dissent / concur in the cached text.

    python show_dissent_lines.py 6 2022 22a0291n-06            (name of the opinion without .pdf)
"""
import re
import sys
from pathlib import Path

court, year, stem = sys.argv[1:4]
path = Path(__file__).resolve().parent / f"c{court}" / year / "text" / f"{stem}.txt"
text = path.read_text(encoding="utf-8")
pages = text.split("\f")
print(f"{path.name}: {len(pages)} pages")
for pno, page in enumerate(pages, 1):
    for line in page.split("\n"):
        if re.search(r"dissent|concurr|joined by|Circuit Judge", line, re.I) and len(line) < 220:
            print(f"  p{pno}: {line.strip()}")

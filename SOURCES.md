# Getting opinions for circuits 1-11

Everything ends up the same way: PDFs or .txt files in `cN\YEAR\opinions\`, then `analyze_opinions.py N YEAR`.
Status key: **tested** = the code is covered by tests on synthetic data; **verified by you** = you ran it on the real site;
**unverified** = I could not reach the site from my sandbox, so treat it as a lead, not a fact.

| Option | Courts | Cost / limits | Status |
|---|---|---|---|
| **A. CourtListener bulk files** (`bulk_extract.py`) | all 1-11 (and others) | free, no API quota, big downloads; coverage and text quality vary by circuit/year; unpublished opinions are patchier | code tested; real files unverified. **Best single route for all circuits at once.** |
| **B. 9th Circuit public export** (`fetch_opinions.py 9 YEAR`) | 9 | free; downloads `opinions-*.gz` (and optionally `memoranda-*.gz` via `--kinds opinions,memoranda`) from the court's S3 bucket, then each PDF with a polite delay | bucket listing verified by you; inner .gz format unverified (`--probe` shows it) |
| **C. Your own URL list** (`fetch_opinions.py N YEAR --urls urls.txt`) | any | one request per PDF, 1+ s delay, resumable, stops on 403/429 | tested |
| **C2. Build that list from saved listing pages** (`links_from_html.py`) | any | zero extra requests if you "Save page as" in your browser | tested |
| **D. 6th Circuit sequential names** (`fetch_ca6.py`) | 6 | you have it working | verified by you |
| **E. Manual PDFs** | any | drag PDFs into the folder; files from the court's site, PACER, Google Scholar, Casetext etc. all work | tested |
| **F. GovInfo USCOURTS** | only "selected" courts, coverage by year unclear | free | NOT implemented - I could not verify which circuits/years exist, and package ids use docket year, not decision year |
| **G. CourtListener API** (`courtlistener_dissents.py` in the old project) | all | 5/min, 50/hr, 125/day | verified by you; only practical for spot checks |

## Recommended
1. Try A for all circuits in one go: `python bulk_extract.py 1-11 2019-2023 --dockets ... --clusters ... --opinions ...`
   (three streaming passes total, text written to disk as it goes).
2. Where A is thin for a circuit/year, fill from B (9th), D (6th) or C/C2 (the others).
3. Compare coverage with `compare_to_old.py`'s unmatched counts.

## Court sites for C/C2 (go to the site, filter to the year, save the results page)
I have not verified the listing-page structure of any of these, and sites change; the search page for each circuit is linked from
uscourts.gov's court locator. If a site blocks automated downloads, do not work around it - save pages/PDFs by hand (E).

## 5th Circuit
Published opinions only.  Primary route (the court's own opinion search, which the user got working):

    python fetch_opinions.py 5 2022 --probe     # lists what it found
    python fetch_opinions.py 5 2022             # -> c5/2022/opinions/

It pages through https://www.ca5.uscourts.gov/opinions?from=2022-01-01&to=2022-12-31&group=flat&page=N&pageSize=50 and keeps only
links under /opinions/pub/ (skips /unpub/, /pord/ published orders, /uord/ unpublished orders).  Paging stops on a short page
(counted over ALL categories, not just published).  `--kinds unpub` fetches the unpublished folder instead.

Fallback if the search page changes: docket-driven.

    python bulk_extract.py 5 2022 --dockets dockets-....csv.bz2 --clusters opinion-clusters-....csv.bz2 --list-dockets ca5_pub_2022.txt
    python fetch_opinions.py 5 2022 --dockets-file ca5_pub_2022.txt     # tries YY-NNNNN-CV0 / CR0 / CV1 / CR1 under /opinions/pub/YY/

(the folder year is the year the appeal was docketed).  Or put URLs in a text file and use `--urls`.
`appointing_party.csv` has ca5 rows (court key `5`) written from memory -- please verify.

Checkpointing (5th Cir.): the listing is saved after every search page to `c5/YEAR/.ca5_pub_urls.json` (URLs + next page), so an interrupted
run resumes at the page it stopped on instead of starting over, and a finished listing is reused without any requests (`--refresh` re-scans).
PDF downloads were already resumable (existing files are skipped); they are now written via a temp file so a kill never leaves a truncated PDF.

## 3rd Circuit (fetch_opinions.py, user-built) and 10th Circuit (fetch_ca10.py)
* 3rd: discovery through the Villanova archive item pages (filed date, docket, precedential flag; 8 concurrent workers, checkpointed by item ID,
  `.ca3_villanova_urls.json` + `ca3_published_urls.txt`), supplemented by the court's recent-precedential page. PDFs come from
  www2.ca3.uscourts.gov/opinarch/YYNNNNp.pdf only (Villanova's own PDF links return 403).
* 10th: court listing https://www.ca10.uscourts.gov/opinions-page?page=N (10/page, OLDEST first, no published flag). The year is found by binary
  search (page numbers drift), checkpointed in c10/YEAR/.ca10_urls.json. Published = a line "PUBLISH" on page 1 of the PDF; unpublished PDFs are
  downloaded, read, discarded and remembered in .rejected_urls.txt. `--all-kinds` keeps everything.
* appointing_party.csv rows for courts 3 and 10 are from memory ("from memory - verify").

## 11th Circuit
`python fetch_opinions.py 11 YEAR [--probe] [--refresh] [--all-kinds]` (code in `fetch_ca11.py`).
Reads the court's published-opinion log `https://media.ca11.uscourts.gov/opinions/pubnew/logname.php?begin=N` (newest first, 20 per page,
Filed Date MM-DD-YYYY) and downloads `https://media.ca11.uscourts.gov/opinions/pub/files/<appeal no.>.pdf` into `c11/YEAR/opinions/ca11_*.pdf`.
Everything in /pub/ is published, so there is no page-1 filter; rehearing `.reh.pdf` files are skipped unless `--all-kinds`.
The year start is found by binary search and checkpointed in `c11/YEAR/.ca11_urls.json`.  The page structure was read from the court's
pages, not tested live from the build sandbox: run `--probe` first.  `appointing_party.csv` has NO court-11 rows yet (needed for party audits).

## 4th Circuit
`python fetch_opinions.py 4 YEAR [--probe] [--all-kinds] [--ca4-enumerate N] [--govinfo]` (code in `fetch_ca4.py`).
The court's own site serves every opinion, back to the 1990s, at `https://www.ca4.uscourts.gov/opinions/<YY><NNNN>.P.pdf` (published) or `.U.pdf` (unpublished):
docket 00-1058 -> `001058.P.pdf`.  Candidate dockets come from GovInfo's per-year sitemap (4th Cir. ~2008-present) or, for earlier years, from
`--ca4-enumerate 9999` (tries every docket number of the year).  A 200 means published and is kept; a 404 means unpublished and is remembered in
`.rejected_urls.txt`.  Files: `c4/YEAR/opinions/ca4_YY-NNNNN.pdf`.  The `.P.pdf` pattern was confirmed by you; the sitemap discovery is untested live.
`appointing_party.csv` ca4 rows are from memory ("verify").

## GovInfo backup (any circuit)
`python fetch_opinions.py 6 2019 --govinfo [--probe] [--all-kinds]` (code in `fetch_govinfo.py`).  GovInfo's U.S. Courts collection lists every case per court and year
(`.../sitemap/USCOURTS/USCOURTS_ca6_2019_sitemap.xml`) and serves `.../content/pkg/USCOURTS-ca6-18-01234/pdf/USCOURTS-ca6-18-01234-0.pdf`.  The listing has no
published flag, so each PDF's page 1 is checked with the per-circuit rules in `fetch_ca10._KNOWN_PUBLISH_RULES` (only 4 and 10 were verified on real files; the
others are best-effort, and a circuit without a rule keeps everything).  Files are named `<court>_<YY-NNNNN>.pdf`; rejected URLs are remembered.  Use it when a
court's own site blocks us or has no usable listing.

## 7th Circuit (`fetch_ca7.py`)
Search: the court's own GET search (OpsOnly=yes), one week per request, checkpointed per week; drops nonprecedential orders with a page-1 check. Files: `c7/YEAR/opinions/ca7_<docket>.pdf`.
Run `python fetch_opinions.py 7 2024 --probe` first; override a mis-detected field with `--ca7-param NAME=VALUE`; fall back to `--govinfo`.
7th Circuit cross-check: the fetch also saves `c7/ca7_roles.csv` (judge + role from the court's index links); after `analyze_opinions.py`, run
`python crosscheck_ca7.py` -> `c7/combined/ca7_crosscheck.tsv` flagging dissent detections that disagree with the index.

## 1st Circuit
`python fetch_opinions.py 1 2022 --probe` first. Index: `https://www.ca1.uscourts.gov/opn/aci?...&field_opn_issdate_value[min][date]=01/01/YYYY&...[max]...=12/31/YYYY&page=N` (0-based pages, published opinions only).
PDFs `.../opnfiles/22-1121P-01A.pdf` saved as `ca1_22-1121.pdf`; an `E` (errata) file is kept only when the docket has no `P` file (`ca1_21-1735E.pdf`). Fallback: `--govinfo`.

## 2nd Circuit
`python fetch_opinions.py 2 2022 --probe` first (the search form could not be inspected, so field names are auto-detected; the probe prints them and saves `ca2_form.html` / `ca2_probe.html`; override with `--ca2-param NAME=VALUE`).
Search: dtSearch form at `ww3.ca2.uscourts.gov/decisions.html` -> result lists `/decisions/isysquery/<guid>/1-50/list` ("Next 50 documents"); rows `docket | caption | MM-DD-YYYY | OPN`. One month per search, checkpointed.
PDFs: `https://ww3.ca2.uscourts.gov/decisions/OPN/18-1841_opn.pdf` (docket without -cv/-ag; lead docket) saved as `ca2_18-1841.pdf`. Only OPN rows kept. Fallback: `--govinfo`.

## 8th Circuit
`python fetch_opinions.py 8 2022 --probe` first (the month page could not be inspected; saves `ca8_probe.html`).
Index: form at `www.ca8.uscourts.gov/monthyear` -> `https://ecf.ca8.uscourts.gov/cgi-bin/opnByMM.pl` with `theMM=01&theYY=2022&A1=Get+Opinions` (GET tried first, then POST). One request per month, checkpointed.
PDFs `https://ecf.ca8.uscourts.gov/opndir/22/01/211014P.pdf` (docket 21-1014; P = published, U = unpublished) saved as `ca8_21-1014.pdf`; only P kept unless `--all-kinds`. If the court's PDF server refuses our requests the run stops; fallback `--govinfo`.

## D.C. Circuit (court code `dc`)
`python fetch_opinions.py dc 2023 --probe` first. Index `https://media.cadc.uscourts.gov/opinions/bydate/2023/9` (one page per month, no pagination; entries = docket link / caption (+ optional "(ORDER)", "(AMENDED OPINION)", "(PUBLIC REISSUED OPINION)") / date).
PDFs `https://media.cadc.uscourts.gov/opinions/docs/2023/09/22-1300-2016387.pdf` saved as `cadc_22-1300.pdf` in `cdc/<year>/opinions`. ORDER entries dropped; per docket the plain entry is kept, else the first amended/reissued one. Unpublished judgments (`/judgments/`) are not fetched. Fallback: `--govinfo`.

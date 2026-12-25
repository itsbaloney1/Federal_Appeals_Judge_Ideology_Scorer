# circuit_opinions

Reads U.S. Courts of Appeals opinions (circuits 1-11 and D.C.) **straight from the opinion text** and, for each decision, works out
the panel, who dissented, which way the court ruled (liberal / conservative / neither), and then scores every judge on a
liberal <-> conservative scale. It runs locally, is free, and needs no API key.

* **Case outcomes (in `case_codings.csv`): +1 = liberal outcome, -1 = conservative, 0 = neither / mixed / unclear / business-vs-business.** Judge *scores* are shown the other way round (conservative = +); see section 3.
* Dissenters' votes are flipped (a dissent against a liberal ruling is a conservative vote).
* Only **contested** cases (at least one dissent) count toward a judge's score by default, since a unanimous panel says little about any one judge.

---

## 1. Install (once)

1. **Python 3.10 or newer** (developed and tested on 3.13) -- download from <https://www.python.org/downloads/>.  On Windows tick **"Add python.exe to PATH"** in the installer.
   Check it worked: `python --version` (on macOS/Linux you may need `python3`).
2. **Get the code**:  `git clone <this repo's URL>` and `cd circuit_opinions` (or download the ZIP from GitHub and unzip it).
3. **(Recommended) a virtual environment**:

        python -m venv .venv
        .venv\Scripts\activate          # Windows      (macOS/Linux:  source .venv/bin/activate)

4. **Install the libraries**:

        pip install -r requirements.txt

   `pypdf`, `requests` and `matplotlib` are the ones you need; `fonttools`, `pdfplumber` and `pytest` are optional (see the comments in `requirements.txt`).
5. **Check the install** (optional):  `python -m pytest tests -q`

## 2. The pipeline at a glance

| step | command | output |
|---|---|---|
| 1. get opinions | `python fetch_opinions.py 5 2019-2023` | PDFs in `c5/<year>/opinions/` |
| 2. read & classify them | `python analyze_opinions.py 5 --years 2019-2023 --jobs 4` | `c5/combined/case_codings.csv`, `judge_votes.csv`, ... |
| 3. **score the judges** | `python judge_ranker.py 5` | `c5/combined/judge_scores.csv` |
| 4. plot / summarize | `python visualize_judges.py` , `python president_stats.py` | PNGs, a table by appointing president |

Court folders are named `c<N>` (`c1` ... `c11`, and `cdc` for the D.C. Circuit). Re-running a step resumes where it left off; extracted PDF text is cached in `c<N>/<year>/text/`.

### Getting the opinions (step 1)
Each court's website is different, so there are several routes (details and status of each in **SOURCES.md**):

    python fetch_opinions.py 5 2022 --probe      # ALWAYS probe first: prints what the court's site returns for a few URLs
    python fetch_opinions.py 5 2022              # one year (resumable: just re-run it)
    python fetch_opinions.py 5 2019-2023         # a range of years; "2019,2021,2023-2024" also works

Court-specific scrapers (`fetch_ca1.py`, `fetch_ca6.py`, ...) are called for you by `fetch_opinions.py`. The fetchers pause between requests and **stop on a 403/429 --
they do not try to get around a block**; if a site refuses you, use another route: CourtListener's free bulk files (`bulk_extract.py`), your own URL list
(`--urls urls.txt`, built with `links_from_html.py` from a saved listing page), `--govinfo` (GovInfo instead of the court's site), or just drop PDFs/.txt files into `c<N>/<year>/opinions/` by hand.
Useful flags: `--all-kinds` (include unpublished opinions where the default is published only), `--delay SECONDS`, `--refresh`.

### Reading the opinions (step 2)
    python analyze_opinions.py 5 --years 2019-2023 --jobs 4        # --jobs = parallel PDF readers
Writes to `c5/combined/`: `case_codings.csv` (one row per case: issue, direction, confidence), `judge_votes.csv` (one row per judge per case),
`needs_review.tsv`, `key_cases.tsv`.  **Re-run this whenever `case_classifier.py` changes.**

---

## 3. HOW THE SCORES ARE MADE -- and how to change them

`judge_ranker.py` turns `judge_votes.csv` into one score per judge.  Everything below is a command-line option, so you can try different settings in seconds
(no need to re-read the PDFs -- only `judge_ranker.py` needs re-running).

    python judge_ranker.py 5                                   # defaults
    python judge_ranker.py 5 --min-votes 10 --shrink 4         # fewer, steadier scores
    python judge_ranker.py 5 --include-unanimous 0.25          # let unanimous cases count a quarter as much
    python judge_ranker.py 5 --peer-strength 0                 # peer_lean becomes identical to lean

### The formula
For each judge, over every case they voted in:

        lean = sum(vote x weight x confidence) / ( sum(weight x confidence) + K )

* **vote** -- +1 if the judge was on the liberal side of the outcome, -1 if conservative (dissents flipped; partial dissents and uncoded cases count 0).
* **weight** -- how much that kind of case matters (set per issue in `case_classifier.py`: abortion, LGBTQ = 2.0; guns, religion, voting, death penalty, immigration = 1.5; routine criminal appeals and procedural rulings count less).
* **confidence** -- how sure the coder was about the case (0-1).
* **K** -- the *shrinkage* (`--shrink`): pulls scores toward 0 so a judge with two lopsided votes doesn't top the table.

### The tuning knobs
| option | default | what it does | when to change it |
|---|---|---|---|
| `--min-votes N` | 3 | hide judges with fewer than N coded votes | raise to 10-15 for steadier rankings; thin samples produce extreme scores |
| `--min-confidence X` | 0.4 | ignore cases the coder was less than X sure about | raise to use only clear-cut cases; lower to use more cases |
| `--shrink K` | 2.0 | the K above: bigger = scores pulled harder toward 0 | raise if judges with few votes still look too extreme; `0` = no shrinkage |
| `--include-unanimous W` | 0 | weight of cases with no dissent (0 = ignored) | try 0.25 to add data for judges who rarely dissent |
| `--peer-strength S` | 1.0 | how strongly the *other* judges on the panel reweight a vote in `peer_lean` | 0 = off, 1 = standard, 2 = very strong |

To change **how much an issue counts**, edit its `weight=` in the `_add(id="...", ...)` list at the top of `case_classifier.py`, then re-run `analyze_opinions.py` and `judge_ranker.py`.

### Which score do I want?  `raw_lean` vs `lean` vs `peer_lean`
`judge_scores.csv` has five score columns:

| column | meaning |
|---|---|
| **`raw_lean`** | the formula with **no shrinkage** (K = 0): the judge's weighted average vote. Honest but noisy for judges with few votes. |
| **`lean`** | the formula **with shrinkage** K (the default headline score). Range -1 to +1: **+1 = always conservative, -1 = always liberal**. |
| **`peer_lean`** | like `lean`, but each vote is **reweighted by who else sat on the panel**. A liberal vote next to two very conservative colleagues counts for *less* (the judge is only more liberal than *them*); a conservative vote next to them counts for *more*; the mirror image on liberal panels. The multiplier is `clamp(1 + peer_strength x vote x mean lean of the OTHER judges, 0.1 .. 2)`. One pass, the voter's own lean is never in the average. |
| `vs_court` | `lean` minus the circuit's overall tilt -- how the judge compares with their own court |
| `peer_vs_court` | the same for `peer_lean` |

**To get `lean`:** run `judge_ranker.py N` and read the `lean` column.  **To get `peer_lean`:** the same run also writes `peer_lean`; nothing extra to switch on. Use `--peer-strength` to tune it (0 makes it equal `lean`).
`judge_ranker.py` also prints a table of all of these to the screen.

**Sign convention:** everything you see is **conservative = +, liberal = -**: the table `judge_ranker.py` prints, `judge_scores.csv`, the plots and `president_stats.py`.
(Case codings from `analyze_opinions.py` still use +1 = liberal outcome; only the judge scores are flipped. `judge_scores.csv` has a `sign` column marking the new convention;
older files without it are flipped automatically when the plots and `president_stats.py` read them.)

### Choosing the metric when you plot or summarize
    python visualize_judges.py --metric lean               # raw_lean | lean | vs_court | peer_lean | peer_vs_court
    python visualize_judges.py 5 9 --metric peer_lean      # only some circuits
    python visualize_judges.py --labels all                # name every dot (default: the most extreme few; none = no names)
    python president_stats.py --min-votes 10               # mean / median / std dev of raw_lean, lean and peer_lean for each appointing president's nominees
    python president_stats.py 5 9 --csv by_president.csv

Plots are written to `c<N>/combined/judge_plot_<metric>.png` (one per circuit) and `judge_super_plot_<metric>.png` (all judges on one line). Dots are coloured by appointing president
(blue = Democratic, red = Republican; darker = more recent), using `appointing_party.csv`.

> **Check `appointing_party.csv` before trusting any by-president numbers.** Several rows were filled in from memory (marked "verify" in the `note` column).

### Looking at the votes behind a score
    python judge_votes_list.py 5 KING            # every coded vote for one judge: vote, role, outcome, issue, year, case
    python explain_case.py 5 2022 "Smith"        # what the classifier read for one case and why it chose that issue and direction

---

## 4. How a case gets classified (short version)
`case_classifier.py` combines an **issue** (e.g. police, immigration, labor, environment) -- each with a liberal/conservative "pole" -- with the **fate** of the claim
(did the party bringing the claim win?). Direction = the issue's pole if the claim succeeded, the opposite if it failed.  The fate comes from the lower-court events
("the district court dismissed ..."), the appellate disposition ("we reverse"), the holding language, and the caption (e.g. "Plaintiff-Appellee").
Business-vs-business and similar disputes with no liberal side are coded 0.  The rules are general: no case names or docket numbers live in the classifier.
Hand-checked cases live in `tests/party_audit_cases*.json` and are used as regression tests (`python -m pytest tests -q`).
**Full step-by-step explanation (issue buckets, poles, overrides, how the claimant and the lower-court winner are found, how votes are assigned): see [METHODOLOGY.md](METHODOLOGY.md).**

---

# Reference (older notes)

## What is what
| file | role |
|---|---|
| analyze_opinions.py | text -> panel, dissenters, direction, votes |
| opinion_coder.py | builds a short third-person summary of the MAJORITY opinion ("We REVERSE ..." -> "The court reversed ...") and classifies it |
| case_classifier.py | issue x outcome rules (+1 liberal, -1 conservative, 0 neither) |
| opinion_parser.py | "Before: ...", dissent headers ("X, Circuit Judge, joined by Y, dissenting") |
| judge_ranker.py | per-judge lean and vs_court |
| summary_analyzer.py | only used by compare_to_old.py to read the old summary files |
| fetch_ca6.py / bulk_extract.py | getting opinions |

## Known limits
* Only two real opinions were available to me while building this (a 5th Cir. en banc and a 6th Cir. PDF); everything else is
  tested on synthetic text. Treat the first comparison as the real test and send me the disagreements.
* Scanned PDFs (no text layer) are skipped and listed as "NO TEXT".
* The classifier reads the majority opinion's opening and its "we affirm/reverse/hold" sentences. Long opinions that bury the
  outcome in unusual wording will come out 0 (neither/unclear) rather than wrong, by design.

## Recording your own reasoning on disagreements
Open `cN\combined\disagreements_<years>.tsv` and fill three columns per row:
- `human_dir`  : +1 liberal outcome, -1 conservative, 0 neither (your truth)
- `human_issue`: the issue you think it is (e.g. `police`)
- `note`       : free text reasoning (e.g. "qualified immunity; affirming a denial lets the suit against the officers continue")
Then `python score_labels.py N 2019-2023` (who is right more often, sign test, issue accuracy) and
`python export_labels.py N 2019-2023 --old-project <path>` (writes labels_*_pseudo.json / labels_*_old.json for evaluate.py).
Compare rankings: `python compare_rankings.py N --old-project <path>` (verify appointing_party.csv first - it is from memory).

## Debugging one case
`python explain_case.py 6 2022 "Bates"` prints the pseudo-summary the classifier actually saw, every issue score with the exact words that
triggered it, and the fate notes. Use it whenever an issue or direction looks wrong.
`claude_adjudication_c6_2019-2023.tsv` holds my reading of 71 of the old-vs-new disagreements (from the summary text only; verify before trusting).

## 9th Circuit notes
- Opinions start with a staff SUMMARY; its dissent paragraph is cut before classification. Unpublished memoranda have no SUMMARY and are coded from the text only (lower confidence).
- Two Smiths / two Fletchers sit on the 9th: they are keyed NRSMITH / MSMITH and WFLETCHER / BFLETCHER. appointing_party.csv has 9th-Circuit rows from memory - verify.
- COVID-19 restriction cases are one issue ("covid": a challenger win is the conservative pole); FOIA is its own issue.
- Known limitation: a dissent that says the majority "did not go far enough" (Foothill Church) is scored as the opposite pole.


## Plots
`python visualize_judges.py [courts...] [--metric lean|raw_lean|vs_court] [--labels extremes|all|none]` reads every `c*/combined/judge_scores.csv` (from `judge_ranker.py`),
colours each judge by appointing president from `appointing_party.csv` (blues/purples = Democratic, reds/oranges = Republican) and writes one plot per circuit
(`c<N>/combined/judge_plot_<metric>.png`) plus a one-line "super plot" of all judges (`judge_super_plot_<metric>.png`).


## Peer-adjusted lean
`judge_ranker.py` also writes `peer_lean` and `peer_vs_court` to `judge_scores.csv`: each vote is reweighted by the average lean of the other judges on the panel (liberal vote beside conservatives counts less, conservative vote beside conservatives counts more, and the mirror image on liberal panels). Colleagues' leans are the plain `lean` scores, and a judge's own lean is never part of their average. One pass. Option: `--peer-strength` (0 = off). Plot it with `python visualize_judges.py --metric peer_vs_court` (or `peer_lean`). Because most panels lean one way, `peer_lean` shifts everyone toward that side; rank by `peer_vs_court`.

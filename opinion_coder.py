"""
opinion_coder.py -- classify a case straight from OPINION TEXT (no summary needed, no online model).

    from opinion_coder import classify_opinion
    coding = classify_opinion(full_text_or_first_pages, title="Whole Womans Health v Paxton")

Opinions are written in the court's own voice ("We REVERSE the judgment of the district court"), while case_classifier was
built for third-person summaries ("The Fifth Circuit reversed ..."). This adapter builds a short pseudo-summary from:
  * the opening paragraphs of the MAJORITY opinion (issue + what the lower court did),
  * every first-person disposition / holding sentence ("We affirm", "we hold that ...", standalone "AFFIRMED"),
    taken from the majority portion only (cut at the first concurrence/dissent header),
rewritten into the third person, then hands it to classify_case().
Pure regex: ~1 ms per opinion once the text is in memory.  PDF text extraction is the slow part (~25 ms/page with pypdf).
"""
from __future__ import annotations

import re

from case_classifier import Coding, classify_case

_VERB = {"affirm": "affirmed", "reverse": "reversed", "vacate": "vacated", "remand": "remanded", "dismiss": "dismissed",
         "deny": "denied", "grant": "granted", "render": "rendered", "hold": "held", "conclude": "concluded",
         "agree": "agreed", "decline": "declined", "enforce": "enforced", "uphold": "upheld", "find": "found",
         "reject": "rejected", "order": "ordered"}
_VERBS = "|".join(_VERB)
_FIRST_PERSON = re.compile(rf"\b(?:we|this court|the court)\s+(?:therefore\s+|thus\s+|accordingly\s+|hereby\s+|also\s+|further\s+)?(?:will\s+(?:therefore\s+|thus\s+|also\s+|accordingly\s+)?)?"
                           rf"({_VERBS})\b", re.I)
_V = r"(?:AFFIRMED|REVERSED|VACATED|REMANDED|DISMISSED|DENIED|GRANTED|RENDERED)"
_STANDALONE = re.compile(rf"^\s*((?:{_V}|PETITION (?:DENIED|GRANTED))(?:\s+IN PART)?(?:[ ,;]+(?:(?:AND|IN PART)[ ,;]*)*{_V}(?:\s+IN PART)?)*)\.?\s*$", re.M | re.I)
_SEPARATE = re.compile(r"^[ \t]*[A-Z][\w.'’\- ]{2,50},\s*(?:(?:Senior|Chief|Circuit|District)\s+)*Judge\b[^\n]{0,160}"
                       r"(?:concurring|dissenting)", re.M | re.I)
_SECTION = re.compile(r"^[ \t]*(?:CONCURRENCE|CONCURRING|DISSENT|DISSENTING)(?:[ ,]+(?:IN|AND|PART|OPINION|IN THE JUDGMENT|FROM|DENIAL|OF|REHEARING|EN BANC))*[ .:]*$", re.M)
_JUDGE_FIRST = re.compile(r"^[ \t]*(?:(?:Senior|Chief|Circuit|District)\s+)*Judge\s+[A-Z][\w.'’\- ]{2,40},?\s*(?:concurring|dissenting)", re.M)
_HEADER_END = re.compile(r"(?:Circuit Judges?|Chief Judge|District Judge)[.,:]?\s*(?:[∗*]+\s*)?\n", re.I)


def majority_text(text: str) -> str:
    """Drop everything from the first concurrence/dissent header on (the majority opinion comes first)."""
    cuts = [m.start() for rx in (_SEPARATE, _SECTION, _JUDGE_FIRST) for m in [rx.search(text[2000:])] if m]
    return text[: 2000 + min(cuts)] if cuts else text


_PASSIVE = re.compile(r"^(?P<subj>[^.]{0,200}?\b(?:judgment|order|decision|sentence|conviction|award|petition|ruling|dismissal|"
                      r"denial|grant|injunction)[^.]{0,120}?)\s+(?:is|are|was|were|be|will be|will also be)\s+(?:hereby\s+)?"
                      r"(?P<v>AFFIRMED|REVERSED|VACATED|REMANDED|DISMISSED|DENIED|GRANTED|UPHELD|ENFORCED)\b(?P<rest>.*)$", re.I)
_COMPOUND = re.compile(rf"((?:\band|,|\bin part|\bbut|\bthen|\bas to [^,]{{1,60}},)\s+)({_VERBS})\b", re.I)
_LOWER_EVENT = re.compile(r"\b(?:affirmed|reversed|vacated|upheld)(?: in part)?,? (?:the |its )?(?:(?:district|bankruptcy|tax) court|agency|Board|BIA|"
                          r"Commission|Secretary|magistrate judge)?['’]?s?\s*(?:(grant|denial|dismissal|entry|certification)\s+of\s+([^,.;]{3,120})|"
                          r"(?:decision|order|judgment|ruling|opinion)\s+(granting|denying|dismissing|enjoining|issuing)\s+([^,.;]{3,120})|"
                          r"((?:partial |final )?summary judgment|(?:partial |final )?judgment)\s+(?:in favor of|for)\s+([^,.;]{3,80}))", re.I)
_EVENT_VERB = {"grant": "granted", "denial": "denied", "dismissal": "dismissed", "entry": "entered", "certification": "certified",
               "granting": "granted", "denying": "denied", "dismissing": "dismissed", "enjoining": "enjoined", "issuing": "issued"}


_PROC = re.compile(r"\b(?:district court|bankruptcy court|magistrate judge|trial court|jury|BIA|Board of Immigration Appeals|Board|ALJ|"
                   r"administrative law judge|agency|Commission|Secretary|Appeals Council|state court)\b[^.]{0,100}?\b(?:granted|denied|dismissed|"
                   r"entered|held|ruled|concluded|found|rejected|sentenced|convicted|enjoined|issued|certified|upheld|vacated)\b|"
                   r"\b(?:pleaded|pled) guilty\b|\bwas (?:convicted|sentenced)\b|\bjury (?:convicted|found|returned)", re.I)


_SUMMARY_DISSENT = re.compile(r"(?:\b(?:Dissenting|Concurring|Partially dissenting|Concurring in part and dissenting in part)\b,?\s+(?:in part,?\s+)?(?:Senior |Chief |Circuit |District )?Judge|"
                              r"\b(?:Senior |Chief |Circuit |District )?Judge\s+[A-Z][\w.'’\-]+(?: [A-Z][\w.'’\-]+)?\s+(?:dissented|concurred|would\b|wrote|disagreed)|"
                              r"\bDissent by Judge\b|\bconcurring in part and dissenting in part\b)")


def _cut_dissent_description(intro: str) -> str:
    """9th-Circuit opinions open with a staff SUMMARY whose last paragraph describes the dissent ("Dissenting, Judge Lee wrote that ...").
    That text argues the opposite outcome, so it is cut (the cut is kept only if enough of the summary remains)."""
    m = _SUMMARY_DISSENT.search(intro)
    return intro[: m.start()].rstrip() if m and m.start() > 250 else intro


def _third_person(sentence: str) -> str:
    s = re.sub(r"\s+", " ", sentence).strip()
    pm = _PASSIVE.match(s)
    if pm:
        s = f"The court {pm.group('v').lower()} {pm.group('subj')[:1].lower() + pm.group('subj')[1:]}{pm.group('rest')}"
    s = _FIRST_PERSON.sub(lambda m: "The court " + _VERB[m.group(1).lower()], s)
    s = _COMPOUND.sub(lambda m: m.group(1) + _VERB[m.group(2).lower()], s)
    s = re.sub(r"\bwe\b", "the court", s, flags=re.I)
    s = re.sub(r"\bour\b", "the court's", s, flags=re.I)
    return s


def pseudo_summary(text: str, intro_chars: int = 1600, max_dispositions: int = 6) -> str:   # max_dispositions kept for compatibility
    body = majority_text(text)
    m = None
    for m in _HEADER_END.finditer(body[:6000]):
        pass                                    # last "...Circuit Judges." line of the caption/panel block
    start = m.end() if m else 0
    block = re.search(r"_{5,}\s*COUNSEL\b.*?_{5,}\s*OPINION\s*_{5,}", body[start:start + 12000], re.S)   # 6th Cir. counsel / appearance block
    if block:
        start += block.end()
    intro = re.sub(r"\s+", " ", body[start:start + intro_chars])
    intro = _cut_dissent_description(intro)
    cut = max(intro.rfind(". "), 0)
    intro = intro[: cut + 1] if cut > 400 else intro
    intro = _third_person(intro)
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z“\"])", re.sub(r"\s+", " ", body[start:]))
    proc = []                                  # procedural history: what the lower court / agency / jury did
    for sent in sentences[:250]:
        if _PROC.search(sent) and 40 < len(sent) < 350 and not _FIRST_PERSON.search(sent):
            t3 = _third_person(sent)
            if t3 not in intro and t3 not in proc:
                proc.append(t3)
            if len(proc) == 4:
                break
    converted = [_third_person(s) for s in sentences if (_FIRST_PERSON.search(s) or _PASSIVE.match(s.strip())) and len(s) < 400]
    converted = [x for x in converted if x not in intro]
    is_dispo = lambda x: re.search(r"^The court (?:affirmed|reversed|vacated|remanded|dismissed|denied|granted|enforced|upheld|rendered)\b", x)
    dispo_s = [x for x in converted if is_dispo(x)][-4:]
    hold_s = [x for x in converted if not is_dispo(x) and not re.match(r"The court agreed\b", x)][-3:]
    dispo = []
    for x in hold_s + dispo_s:
        for m in _LOWER_EVENT.finditer(x):      # "affirmed the district court's denial of qualified immunity" -> also state what the lower court did
            if m.group(5):
                dispo.append(f"The district court {'granted summary judgment' if 'summary' in m.group(5).lower() else 'entered judgment'} in favor of {m.group(6).strip()}.")
                continue
            kind = (m.group(1) or m.group(3)).lower()
            obj = (m.group(2) or m.group(4)).strip()
            if kind == "denial" and re.match(r"(?:summary judgment|the motion for summary judgment)\s+(?:to|for|as to)\s+(?:the\s+)?(?:defendants?|officers?|deputy|deputies|"
                                             r"detective|sheriff|city|county|township|(?:Officer|Defendant|Detective|Deputy)\b)", obj, re.I):
                obj = "the defendants' motion for summary judgment based on qualified immunity"
            dispo.append(f"The district court {_EVENT_VERB[kind]} {obj}.")
        dispo.append(x)
    stand = ["The court " + re.sub(r"\s+", " ", re.sub(r"[,;]\s*(?=and\b)|[,;]", ",", m2.group(1).lower())).strip() + "."
             for m2 in _STANDALONE.finditer(body)]          # keeps "in part" ("affirmed in part, reversed in part, and remanded")
    picked = proc + dispo + stand[-2:]
    return (intro + " " + " ".join(picked)).strip()


def classify_opinion(text: str, title: str = "", contested: bool = False) -> Coding:
    # analyze_opinions prepends "Caption roles: Plaintiff-Appellee; Defendant-Appellant." to the opinion text.  pseudo_summary() starts reading after
    # the panel line, which would silently drop it, so it is split off here and put back in front of the pseudo-summary (as pseudo_summaries.tsv shows it).
    roles = ""
    m = re.match(r"\s*(Caption roles: [^\n]*?(?:Appellants?|Appellees?)\.)\s", text)
    if m:
        roles, text = m.group(1) + " ", text[m.end():]
    r = classify_case(roles + pseudo_summary(text), title, contested=contested)
    r.backend = "opinion-rules"
    return r

"""
case_classifier.py -- code a circuit-court summary as liberal / conservative / neither.

HOW IT WORKS (and why it replaces the old zero-shot approach)
--------------------------------------------------------------
The old pipeline asked an NLI model three independent multiple-choice questions
("what topic?", "did the plaintiff support the topic side?", "did the court rule for the
plaintiff?") and then combined them with a fixed topic -> liberal/conservative table.
Problems: the hypotheses were not things NLI models can verify ("ruled in favor of the
guns side"), every case was forced into a topic (so contract disputes became "business"),
and a topic had ONE fixed ideological direction ("criminal = liberal") regardless of who
was actually asking for what.

Here every case is coded in three steps:

 1. ISSUE   -- which kind of dispute is this?  Each issue is defined by the *claim* it is about
               (e.g. "a challenge to a gun law", "an asylum claim", "an employee's
               discrimination claim") and has a direction: the ideological direction of the
               outcome if that claim SUCCEEDS.  Patent/bankruptcy/contract/etc. are explicit
               NEUTRAL issues, so "neither" is a real answer instead of a leftover bucket.
               Some issues have direction overrides (a pro-life sidewalk counselor's claim is
               coded opposite to an abortion clinic's claim).

 2. FATE    -- did that claim succeed on appeal?  Combines
                 (a) what the lower court did to the claim (dismissed / enjoined / ...),
                 (b) what the appeals court did (affirmed / reversed / granted the petition ...),
                 (c) holding language ("not entitled to qualified immunity", "substantial
                     evidence supports ...").
               'Affirmed' and 'reversed' mean nothing alone; they only mean something relative
               to who won below.  That relative reading is what the old XOR logic was missing.

 3. DIRECTION = issue direction x claim fate   (+1 liberal outcome, -1 conservative, 0 neither)
    plus a confidence and a weight (routine/procedural rulings count for less).

Mixed dispositions ("affirmed in part, reversed in part") and low-confidence calls are coded 0
and flagged `needs_review` instead of being guessed.

Convention: +1 = liberal outcome, -1 = conservative outcome (same sign as your old judge_ranker).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, asdict
from typing import Optional

# --------------------------------------------------------------------------------------
# Issue taxonomy
# --------------------------------------------------------------------------------------
# direction : ideological direction of the outcome if the issue's CLAIM succeeds
# weight    : how much one vote on this issue counts in the judge score
# priority  : tie-breaker / specificity bonus (specific issues beat generic ones)
# patterns  : (regex, score) -- each distinct pattern counts once
# overrides : (regex, direction) -- first match replaces `direction` (who is the claimant?)


@dataclass
class Issue:
    id: str
    label: str
    direction: int
    weight: float
    priority: int
    patterns: list
    overrides: list = field(default_factory=list)


def _p(*pairs):
    return [(re.compile(rx, re.I), w) for rx, w in pairs]


def _o(*pairs):
    return [(re.compile(rx, re.I | re.S), d) for rx, d in pairs]


ISSUES: dict[str, Issue] = {}


def _add(**kw):
    kw["patterns"] = _p(*kw["patterns"])
    if "overrides" in kw:
        kw["overrides"] = _o(*kw["overrides"])
    ISSUES[kw["id"]] = Issue(**kw)


_add(id="guns", label="Gun rights / regulation", direction=-1, weight=1.5, priority=10, patterns=[
    (r"second amendment", 4), (r"\bbruen\b|\bheller\b", 4), (r"922\(g\)|felon[- ]in[- ]possession", 3),
    (r"gun[- ]rights|gun owners|firearms? (?:law|ban|regulation|licensing|ordinance|rule|restriction)", 3),
    (r"\batf\b|bureau of alcohol", 2), (r"short-barreled|stabilizing brace|pistol|\brifles?\b|assault weapon", 2),
    (r"\bmagazines?\b", 1.5), (r"\bfirearms?\b|\bguns?\b|ammunition|concealed[- ]carry", 1.0),
    (r"historical tradition of firearm", 3), (r"3d[- ]printed (?:gun|firearm)|munitions list|ghost guns?|undetectable firearm", 4)],
    overrides=[(r"3d[- ]printed|ghost guns?|undetectable firearm", +1)])

_add(id="abortion", label="Abortion", direction=+1, weight=2.0, priority=10, patterns=[
    (r"abortion", 4), (r"admitting privileges", 2), (r"planned parenthood", 3),
    (r"\bdobbs\b|roe v|planned parenthood v\.? casey", 3), (r"sidewalk counsel|buffer zone", 2),
    (r"pregnancy (?:resource|center)|crisis pregnancy", 3)],
    overrides=[(r"sidewalk counsel|pro-life|anti-abortion|pregnancy (?:resource|center)|crisis pregnancy|"
                r"buffer zone|bubble zone|abortion protest", -1)])

_add(id="lgbtq", label="LGBTQ / gender identity", direction=+1, weight=2.0, priority=10, patterns=[
    (r"transgender|gender[- ]affirming|gender identity|gender dysphoria|nonbinary", 5),
    (r"same-sex|sexual orientation|\blgbtq?\b|homosexual|lesbian|\bgay\b|bisexual", 4),
    (r"\bpronouns?\b", 4)],
    overrides=[(r"(?:preferred|gender|students?|teachers?|school|employees?)[^.]{0,40}pronouns?[^.]{0,40}(?:polic|requir|compel|force|object)|(?:polic|requir|compel|forc|mandat)[^.]{0,80}pronouns?|religious (?:grounds|objection|beliefs)|objects? to same-sex|"
                r"conversion therapy|sexual orientation change efforts|(?:change|changing|alter\w*) a minor['’]?s (?:sexual orientation|gender identity)|(?:web|graphic) designer|wedding (?:website|vendor|photograph|cake|florist)|"
                r"parents?[^.]{0,100}(?:notif|inform)|parental rights|(?:girls'|women's) (?:sports|teams)", -1)])

_add(id="religion", label="Religious liberty (free exercise / accommodation)", direction=-1, weight=1.5,
     priority=9, patterns=[
    (r"free exercise", 4), (r"religious freedom restoration|\brfra\b", 4), (r"rluipa|religious land use", 4),
    (r"religious (?:exemption|accommodation|liberty|freedom|objection|beliefs?|grounds)", 3),
    (r"religious accommodation", 4), (r"ministerial exception|church autonomy", 4),
    (r"\bchurch(?:es)?\b|synagogue|mosque|congregation|diocese|religious (?:school|employer|organization)", 2),
    (r"\bfulton v\.? city of philadelphia|catholic social services", 5), (r"sincerely held", 2), (r"\bworship\b", 1.5), (r"equal access act|fellowship of christian|religious (?:club|student group)|christian (?:club|group|athletes|student)", 5)],
    overrides=[(r"\binmates?\b|\bprisoners?\b|incarcerated|\bprison\b|correctional (?:facility|department)|\bjail\b|"
                r"native american|\btribal\b|eagle feather|\bindigenous\b|\bsikh\b|\bhijab\b|rastafar|santer[ií]a", +1)])

_add(id="establishment", label="Establishment Clause (church-state separation)", direction=+1, weight=1.5,
     priority=9, patterns=[
    (r"establishment clause", 5), (r"\bprayer\b", 2), (r"ten commandments|nativity|cr[eè]che|religious display", 3),
    (r"cross (?:display|memorial)|school chaplain", 3), (r"sectarian", 1)])

_add(id="affirmative_action", label="Race-conscious programs", direction=-1, weight=1.5, priority=9, patterns=[
    (r"race[- ]conscious|affirmative action|race-based (?:admissions|preferences?|scholarship)|racial preferences?", 5),
    (r"students for fair admissions", 5), (r"set-aside|disadvantaged business enterprise", 4),
    (r"diversity (?:program|policy)", 3), (r"\badmissions\b", 1.5)])

_add(id="voting", label="Voting / elections", direction=+1, weight=1.5, priority=9, patterns=[
    (r"voting rights act|section 2 of the (?:voting rights )?act", 5), (r"\bvoters?\b|\bvoting\b|\bballots?\b", 3),
    (r"redistrict|gerrymander|at-large|early voting|absentee|mail-in|polling place|disenfranchis", 4),
    (r"voter id|photo identification|right to vote|felony convictions", 3),
    (r"election districts?|malapportion|vote dilution|supreme court election|judicial elections?", 4), (r"\belections?\b", 1.5)],
    overrides=[(r"minor part(?:y|ies)|top[- ]two|qualified political part|party (?:preference|designation|registration)|ballot (?:label|designation)", 0),
               (r"\b(?:rnc|republican (?:national committee|party|congressional)|state republican party|trump campaign)\b|"
                r"challenged[^.]{0,60}(?:extension of|extended|expansion of)", -1)])

_add(id="death_penalty", label="Death penalty", direction=+1, weight=1.5, priority=8, patterns=[
    (r"sentenced to death|death sentence|death[- ]sentenced|death penalty|death row", 6),
    (r"(?<!venture )(?<!private )capital (?:murder|case|sentence|defendant|punishment)", 4), (r"stay of execution|(?:date|method|scheduled|pending) (?:of )?execution|lethal injection", 4),
    (r"penalty phase|mitigating (?:evidence|circumstances)", 3)])

_add(id="immigration", label="Immigration", direction=+1, weight=1.5, priority=8, patterns=[
    (r"\basylum\b", 4), (r"board of immigration appeals|\bbia\b|immigration judge", 4),
    (r"(?:withholding of|cancellation of|order of|proceedings|ordered) removal|removal (?:proceedings|order)", 3),
    (r"noncitizens?|\baliens?\b|undocumented|deportation|\bbond hearings?\b|immigration", 3),
    (r"convention against torture", 3), (r"\bdaca\b|temporary protected status|\btps\b", 4),
    (r"native and citizen of|native of", 3), (r"petition for review", 1)],
    overrides=[(r"(?<!united )\bstates?\b[^.]{0,40}\b(?:challenged|sued)\b[^.]{0,80}"
                r"(?:daca|enforcement|immigration policy|priorities|border)|\bgeo group\b|corecivic|private (?:detention|prison)|intergovernmental immunity", -1)])

_add(id="police", label="Police misconduct / qualified immunity", direction=+1, weight=1.0, priority=6, patterns=[
    (r"qualified immunity", 3), (r"excessive force", 4), (r"\b1983\b", 2), (r"police|\bofficers?\b|deputy|sheriff", 1.5),
    (r"false arrest|malicious prosecution|unlawful arrest|wrongful arrest|\bmonell\b", 3),
    (r"deadly force|fatally shot|\bshot\b|taser", 3), (r"patterns? or practices?|pattern-or-practice|juvenile justice|youth court|school-to-prison", 3), (r"fourth amendment", 1.5), (r"warrant requirement|administrative search|unreasonable search|tire chalking|chalking", 3)])

_add(id="prison", label="Prisoner / detention conditions", direction=+1, weight=1.0, priority=6, patterns=[
    (r"prisoners?|inmates?|incarcerated|prison (?:officials|conditions|guards)|\bjail\b|pretrial (?:detention|detainees?)|cash bail|\bbail\b", 2.5),
    (r"eighth amendment", 2), (r"deliberate indifference", 3), (r"solitary confinement|conditions of confinement|pretrial detainees|money bail|cash bail", 4),
    (r"prison litigation reform act|\bplra\b", 3), (r"bureau of prisons|\bBOP\b|federal (?:prison|correctional)|\b2241\b|elkton", 4)])

_add(id="discrimination", label="Discrimination (employment / housing / education)", direction=+1, weight=1.0,
     priority=6, patterns=[
    (r"title vii|title ix|title vi\b", 3), (r"americans with disabilities|\bada\b|rehabilitation act", 3),
    (r"age discrimination|\badea\b", 4), (r"equal pay act", 4), (r"(?<!viewpoint )(?<!content )(?<!content-based )(?<!speaker )discriminat", 2),
    (r"hostile work environment|harassment", 3), (r"disparate (?:impact|treatment)", 3),
    (r"fair housing|section 1981", 4), (r"comparator", 2),
    (r"individuals with disabilities (?:in )?education act|\bidea\b|free appropriate public education|\bfape\b|special education|\biep\b", 5), (r"\bterminated\b|\bfired\b|\bemployer\b", 1)],
    overrides=[(r"\bchristian\b|evangelical|\bchurch(?:es)?\b|\bpastor\b|\bbible\b|equal access act", -1)])

_add(id="benefits", label="Government benefits", direction=+1, weight=1.0, priority=6, patterns=[
    (r"social security|supplemental security income|\bssi\b|\bssdi\b", 4), (r"\balj\b|administrative law judge", 2),
    (r"disability benefits|medicaid|medicare|food stamps|\bsnap\b|public assistance|unemployment (?:benefits|compensation)", 4),
    (r"veterans'? (?:benefits|disability)", 4), (r"\bclaimants?\b", 2)])

_add(id="labor", label="Labor / wage-and-hour", direction=+1, weight=1.0, priority=6, patterns=[
    (r"national labor relations|\bnlrb\b|unfair labor practice|collective bargaining", 5),
    (r"\bunions?\b", 3), (r"fair labor standards|\bflsa\b|overtime|minimum wage|unpaid wages|wage[- ]and[- ]hour", 4),
    (r"workers'? compensation", 3), (r"railway labor act|\bcba\b|collective bargaining agreement|grievance", 4), (r"enforcement of (?:its|the board's) order", 3)],
    overrides=[(r"railway labor act|preempt\w*[^.]{0,80}(?:collective bargaining|labor management relations act|section 301)|(?:collective bargaining|labor management relations act|section 301)[^.]{0,80}preempt", -1)])

_add(id="environment", label="Environmental protection", direction=+1, weight=1.0, priority=6, patterns=[
    (r"environmental (?:groups?|review|organizations?|impact)|conservation (?:groups?|organizations?)", 4),
    (r"sierra club|earthjustice|center for biological diversity", 5),
    (r"national environmental policy act|\bnepa\b|endangered species act|threatened species|wetlands", 4),
    (r"clean (?:air|water) act|clean water|clean air", 3), (r"effluent|emissions?|pollut|wastewater|toxic|best available technology", 3),
    (r"toxic substances control act|\btsca\b|lead[- ]based paint|dust[- ]lead|\bfifra\b|pesticides?|fish and wildlife service|\busfws\b|critical habitat|listed (?:species|as threatened)", 4),
    (r"pipeline|logging|forest service|right-of-way", 2), (r"\benvironmental\b|\btribes?\b", 1)],
    overrides=[(r"\b(?:industry|oil and gas|coal|mining|timber|developers?|ranchers?|farmers?|landowners?)\b"
                r"[^.]{0,40}\b(?:challenged|petitioned|sued)\b|dormant commerce|commerce clause|petrochemical|trucking associations?", -1)])

_add(id="covid", label="COVID-19 restrictions (challenger = conservative pole)", direction=-1, weight=1.0, priority=10, patterns=[
    (r"covid|coronavirus|pandemic", 10), (r"emergency (?:executive )?orders?|executive orders? (?:prohibit|restrict)", 3), (r"stay[- ]at[- ]home|lockdown|public[- ]health order|mask(?:ing)? (?:mandate|requirement)|vaccine mandate|vaccination (?:mandate|requirement)|capacity limits?|gathering (?:limits|restrictions)|shelter[- ]in[- ]place", 4)],
    overrides=[(r"\btuition\b|refunds? of (?:fees|tuition)|\bstudents?\b[^.]{0,80}\b(?:refund|fees)\b|\binmates?\b|\bprisoners?\b|detainees?|detention facility|civil detainee|\btenants?\b|eviction moratorium[^.]{0,80}(?:upheld|defend)|workers?\b[^.]{0,40}\bunsafe", +1)])

_add(id="foia", label="Freedom of Information Act (requester wins = liberal)", direction=+1, weight=0.8, priority=9, patterns=[
    (r"freedom of information act|\bfoia\b", 6), (r"exemption [1-9]\b|glomar|vaughn index", 3)])

_add(id="regulation", label="Challenge to agency regulation (business)", direction=-1, weight=1.0, priority=2, patterns=[
    (r"arbitrary and capricious|administrative procedure act", 2), (r"rulemaking|agency (?:rule|action|authority)|\bthe rule\b|\ba rule\b|\bepa rule", 2),
    (r"\b(?:fda|epa|fcc|ferc|ftc|osha|cfpb|hhs|cftc)\b|department of (?:energy|transportation|labor|health)|occupational safety and health|review commission", 2), (r"\bsec\b", 1), (r"cease and desist|alcoholic beverage", 3), (r"\bosha\b|osh act|mine safety|\bmshra?\b|safety and health review", 4), (r"skilled nursing facility|civil money penalt|departmental appeals board|centers for medicare", 4),
    (r"industry (?:petitioners?|groups?|associations?)|trade association|chamber of commerce|pharmaceutical|manufacturers?|energy compan", 2),
    (r"exceeded (?:its|the agency's) (?:statutory )?authority|major questions|chevron|loper bright|nondelegation|statutory authority", 3),
    (r"petitions? for review", 1)],
    overrides=[(r"(?:environmental|community|public[- ]health|consumer|conservation|children'?s|safety|workers'?|civil rights)\s+(?:groups?|organizations?|advocates?|advocacy|petitioners?|plaintiffs?)|"
                r"aquaculture|fish farm|\bnrdc\b|natural resources defense|sierra club|earthjustice|a community voice|center for biological|public citizen|center for food safety|physicians for|trout unlimited|audubon|wilderness society|riverkeeper|waterkeeper|\bpebble\b|(?:putative|proposed) class|on behalf of (?:themselves|himself|herself) and all[^.]{0,80}preempt|preempt[^.]{0,200}\bplaintiffs\b", +1)])

_add(id="arbitration", label="Enforcing arbitration clauses", direction=-1, weight=1.0, priority=8, patterns=[
    (r"(?:compel|compelled|compelling|motion to compel) arbitration", 4),
    (r"arbitration (?:agreement|clause|provision)", 3), (r"federal arbitration act|\bfaa\b|class[- ]action waiver", 2)])

_add(id="consumer_tort", label="Consumer / injury / insurance plaintiffs", direction=+1, weight=1.0, priority=5, patterns=[
    (r"class (?:action|certification|certif)|certif(?:y|ied|ication) (?:of )?(?:a |the )?class", 3),
    (r"\bconsumers?\b", 2), (r"deceptive|unfair (?:trade|business) practices|consumer protection", 3),
    (r"putative class|refund", 3), (r"equal credit opportunity|\becoa\b|truth in lending|\btila\b|guarantor[^.]{0,80}applicant", 6), (r"fair credit reporting|\bfcra\b|fair debt collection|\bfdcpa\b|telephone consumer protection|\btcpa\b|data (?:broker|breach)", 4),
    (r"personal injury|negligence|wrongful death|products? liability|defective|malpractice", 2.5),
    (r"\binsurer\b|\binsured\b|insurance (?:policy|coverage|company)|bad faith (?:denial|claim|failure|refusal)", 3)])

_add(id="property", label="Property rights / takings", direction=-1, weight=1.0, priority=5, patterns=[
    (r"\btakings\b|\bregulatory taking|\btaking(?:s)? (?:claim|clause)|clause'?s? taking|just compensation|eminent domain|inverse condemnation|physical taking|unconstitutional taking", 5),
    (r"property rights|landowners?|property owners?", 3), (r"\bzoning\b", 2), (r"civil forfeiture", 4), (r"compensable property interest", 3),
    (r"\branchers?\b|grazing", 1)])

# Free speech has NO default direction: it is only coded when the content identifies a pole.
_add(id="speech", label="Free speech", direction=0, weight=1.0, priority=3, patterns=[
    (r"first amendment|free speech|freedom of speech|compelled (?:\w+ )?speech|commercial speech|viewpoint discrimination|prior restraint|public forum|protected speech", 3),
    (r"\bspeech\b", 1), (r"\bprotest|demonstrat|reporter|journalist|newsgathering|\bpress\b", 2)],
    overrides=[(r"day[- ]laborers?|worker center|workplace project|solicitation of employment|immigrant workers", +1),
               (r"adult (?:book|video|entertainment|store|business)|sexually oriented|\bobscen|\bnude\b|nudity|\bconviction\b|convicted|indictment|criminal (?:statute|prosecution)|telephone harassment", +1),
               (r"commercial speech|trade association|campaign (?:finance|contribution)|religious (?:speech|speaker)|"
                r"anti-abortion|pro-life|conservative (?:students?|speakers?|group)|pronoun|same-sex wedding|"
                r"(?:web|graphic) designer", -1),
               (r"protest|demonstrat|\brally\b|journalist|reporter|newsgathering|\bpress\b|whistleblow|picket|"
                r"filming (?:police|officers)", +1)])

_add(id="criminal", label="Criminal procedure / sentencing / habeas", direction=+1, weight=0.6, priority=1, patterns=[
    (r"\bconvicted\b|\bconvictions?\b", 1.5), (r"revocation|supervised release", 2), (r"rearraign|arraignment|pretrial release|conditions? of (?:pretrial )?release", 3.5), (r"pleaded guilty|guilty plea", 2), (r"\bsentenc", 1.5),
    (r"suppress", 2.5), (r"indict", 2), (r"habeas", 3), (r"ineffective assistance|strickland", 3),
    (r"\b2255\b|\b2254\b|aedpa", 3), (r"miranda", 3), (r"fourth amendment", 2), (r"probable cause|warrantless", 2),
    (r"supervised release", 2), (r"procedurally unreasonable|substantively unreasonable", 3), (r"\bbrady\b", 3),
    (r"confrontation clause", 3), (r"armed career criminal|\bacca\b|first step act|compassionate release", 3),
    (r"competent to stand trial|lacked capacity to stand trial|competency|civil commitment|committing defendant|involuntary (?:hospitalization|medication)", 3),
    (r"drug trafficking|conspiracy to distribute|possession with intent|bank robbery|murder|methamphetamine|cocaine|child pornography|illegal(?:ly)? re-?entr", 2),
    (r"relevant conduct|guidelines range|\busssg\b|sentencing enhancement|enhanced (?:his|her) sentence|presentence|\d+[- ]months? sentence|sentence for", 3), (r"state court's decision", 1)])

# ---- explicit NEUTRAL issues (direction 0): recognised so they are not forced into a political bucket
_NEUTRAL = {
    "patent": [(r"\bpatents?\b|obviousness|claim construction", 4)],
    "trademark_copyright": [(r"trademark|copyright|lanham act|likelihood of confusion|unfair competition|trade dress", 4)],
    "bankruptcy": [(r"bankruptcy|\bdebtors?\b|chapter (?:7|11|13)\b|\btrustee\b|preferential (?:payment|transfer)|automatic stay", 4)],
    "commercial": [(r"breach of contract|licens(?:ing|or|ee)|\bcontract\b|reinsurance|arbitration (?:panel|award)|"
                    r"confirm(?:ed)? the award|two (?:companies|corporations)|commercial (?:dispute|lease|transaction|litigation|contract)", 3)],
    "maritime": [(r"admiralty|maritime|navigable waters|shipowner|\bvessel\b|limitation of liability|jones act", 4)],
    "civil_procedure": [(r"removal to federal court|removed (?:the|this) (?:case|action)|motion to remand|diversity jurisdiction|"
                         r"personal jurisdiction|\bvenue\b|forum non conveniens|forum[- ]selection", 3)],
    "tax": [(r"\birs\b|internal revenue|tax court|\btaxpayer\b|income tax|tax (?:liability|assessment)", 3)],
    "securities_antitrust": [(r"securities (?:fraud|exchange act)|antitrust|sherman act|\bmerger\b|\bsec alleged|investors", 3)],
    "family": [(r"hague convention|international child abduction|child custody|custody (?:dispute|determination)|habitual residence", 5)],
    "student_discipline": [(r"expelled|disciplinary (?:proceeding|hearing)|sexual misconduct", 3)],
}
for _id, _pats in _NEUTRAL.items():
    _add(id=_id, label=_id.replace("_", " ").title() + " (not ideological)", direction=0, weight=0.0, priority=4, patterns=_pats)

NEUTRAL_IDS = set(_NEUTRAL)
MIN_ISSUE_SCORE = 3.0

# --------------------------------------------------------------------------------------
# Sentence handling
# --------------------------------------------------------------------------------------
_ABBREV = re.compile(r"\b(U\.S\.C?|D\.C|v|Cir|No|Inc|Corp|Co|Ltd|St|Mr|Ms|Dr|Jr|Sr|e\.g|i\.e|Fed|Supp|Ct|S)\.", re.I)


_GLUED = re.compile(r"([a-z]{2}[.!?])(?=[A-Z][a-z])")


def split_sentences(text: str) -> list[str]:
    text = _GLUED.sub(r"\1 ", text)   # scraped summaries often lack the space: "remanded.On remand"
    t = _ABBREV.sub(lambda m: m.group(0).replace(".", "․"), text.replace("\n", " "))
    parts = re.split(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z\"'(])", t)
    return [p.replace("․", ".").strip() for p in parts if p.strip()]


APPELLATE = re.compile(
    r"court of appeals|appeals court|\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh)\s+circuit"
    r"|\bd\.?c\.? circuit|federal circuit|\bthe panel\b"
    r"|applying [^.]{0,60}(?:does|do) not (?:offend|violate) the (?:second|first) amendment"
    r"|\bthe court found no (?:error|abuse|merit|reversible|basis)"
    r"|\bthe (?:circuit )?court (?=(?:affirmed|reversed|vacated|held|concluded|granted|denied|dismissed|remanded|upheld|rejected|enforced)\b)",
    re.I)
LOWER_AGENT = re.compile(
    r"district court|bankruptcy court|magistrate|trial court|court of federal claims|tax court|immigration judge|\bij\b|"
    r"board of immigration appeals|\bbia\b|\balj\b|administrative law judge|commissioner|\bagency\b|\bjury\b|state court|"
    r"court below|\bboard\b|\bsecretary\b|county court|superior court", re.I)

# --------------------------------------------------------------------------------------
# Step 2: fate of the claim
# --------------------------------------------------------------------------------------
CLAIMANT_WORD = r"(?:plaintiffs?|petitioners?|claimants?|appellants?|the class|taxpayers?|his|her)"

_PARTY: dict = {"claim": set(), "def": set()}
_STOP_TOK = {"united", "states", "america", "company", "corporation", "county", "city", "court", "district", "school", "board", "state", "estate", "individual",
             "individually", "official", "capacity", "behalf", "others", "similarly", "situated", "department", "committee", "association", "attorney", "general",
             "warden", "commissioner", "director", "appellant", "appellee", "plaintiff", "defendant", "petitioner", "respondent", "inc", "corp", "llc", "unknown",
             "personal", "representative", "administrator", "guardian", "litem", "through", "their", "other", "with", "from", "this", "that", "the", "and", "for", "ltd", "usa", "its", "not", "all", "who", "per", "res", "rel", "dba", "inc", "llc"}


_UNION_RX = re.compile(r"\b(?:(?<!credit )(?<!kline )unions?(?! (?:pacific|carbide|oil|electric|bank|planters|camp|fire|county|city|school|township))|workers|employees|afl-?cio|teamsters|brotherhood of|local \d+|united (?:steel|food|auto|mine)|seiu|ufcw|ibew|machinists|labor council|nurses|teachers|fraternal order of police|police (?:benevolent|officers?) (?:association|union)|firefighters|federation of (?:teachers|state|federal|labor)|congress of industrial organizations)\b", re.I)
_ENVIRO_RX = re.compile(r"sierra club|natural resources defense|\bnrdc\b|earthjustice|environmental|conservation|wildlife|center for biological|center for food safety|riverkeeper|waterkeeper|friends of the earth|public citizen|audubon|wilderness|greenpeace|physicians for|clean (?:air|water)|ecolog|national parks", re.I)
_BUSINESS_RX = re.compile(r"\b(?:inc|llc|l\.l\.c|corp|corporation|company|co|ltd|lp|industries|distributors|manufacturers|pharmaceuticals?|airlines?|utilit\w*|electric|power|casino|resorts?|transport\w*|trucking|mining|coal|oil|gas|energy|chamber of commerce|restaurants?|petroleum|chemicals?|timber)\b\.?", re.I)
_GOV_NAME_RX = re.compile(r"\b(?:agency|administration|department|commission|board|bureau|secretary|administrator|commissioner|director|nlrb|epa)\b", re.I)
_AGENCY_FIRST_RX = re.compile(r"\b(?:secretary|administrator|commissioner|nlrb|national labor relations board|environmental protection agency|epa|federal trade commission|director)\b", re.I)


def _party_kind(name: str):
    """What kind of party a caption name is: 'union' (workers' side), 'enviro', 'business', 'agency', or None when unclear."""
    n = name or ""
    if re.match(r"\W*(?:united states|state of|people of|commonwealth)\b", n, re.I):
        return None
    if _GOV_NAME_RX.search(n) and not _UNION_RX.search(n) and not _BUSINESS_RX.search(n):
        return "agency"
    if re.match(r"\W*(?:federal|national|public utilit\w+|securities|environmental|equal|consumer|occupational|nuclear|mine)\b", n, re.I) and _GOV_NAME_RX.search(n):
        return "agency"          # "Federal Energy Regulatory Commission": the word 'energy' does not make it a company
    if _UNION_RX.search(n) and not (re.search(r"\b(?:inc|llc|corp|corporation|company|co|ltd|railroad|railway)\b\.?", n, re.I) and not re.search(r"workers|employees|afl-?cio|teamsters|local \d+|lodge \d+|fraternal order|firefighters|police (?:benevolent|officers?)", n, re.I)):
        return "union"
    if _ENVIRO_RX.search(n) or re.search(r"\bpreservation\b|\bconservancy\b|\bland trust\b", n, re.I):
        return "enviro"
    if re.search(r"non-?profit|not-for-profit", n, re.I):
        return None              # "an Oregon non-profit corporation" is not a company
    if _AGENCY_FIRST_RX.search(n) and not _BUSINESS_RX.search(n):
        return "agency"
    if _BUSINESS_RX.search(n) or re.search(r"\bbuilders\b|\bcontractors\b|\brealtors\b|\bretailers\b|\btrade association\b|\bindustry association\b", n, re.I):
        return "business"
    return None


def _kind_pole(issue_id: str, text: str):
    """Challenges to a government agency (labor / regulation / environment): the caption's first party is the petitioner.  A union or environmental group petitioning against an agency
    makes 'claim succeeds' the liberal outcome; a company petitioning makes it the conservative one; an agency petitioning to enforce/defend its rule is the liberal side.
    Returns (direction, note) or None when the caption doesn't say."""
    if issue_id not in ("labor", "regulation", "environment"):
        return None
    k1, k2 = _PARTY.get("kind1"), _PARTY.get("kind2")
    if re.search(r"motion to intervene[\s\S]{0,400}(?:conservation|environmental)|(?:conservation|environmental)[^.]{0,80}groups?[^.]{0,200}(?:intervene|intervention)", text, re.I):
        return None          # the appeal is the intervenors' (environmental groups), not the first-named plaintiff's
    if k1 in ("union", "enviro") and k2 not in ("union", "enviro"):
        return +1, f" ({k1} petitioner v. agency -> +1)"
    if issue_id == "labor" and k1 == "business" and k2 == "union":
        return -1, " (employer v. union -> -1)"
    if k1 == "business" and k2 in ("agency", None) and (issue_id != "labor" or re.search(r"labor relations board|\bnlrb\b", text, re.I) or k2 == "agency"):
        return -1, " (company petitioner v. agency -> -1)"
    if k1 == "agency" and issue_id in ("regulation", "environment"):
        return +1, " (agency/secretary petitioner -> +1)"
    return None


def set_parties(title: str) -> None:
    """Remember which names are on the claimant side / defendant side of the caption ('X v. Y'; a prosecution 'United States v. X' makes X the claimant)."""
    _PARTY["claim"], _PARTY["def"] = set(), set()
    _PARTY["kind1"] = _PARTY["kind2"] = _PARTY["pet_claimant"] = None
    _PARTY["first_gov"] = False
    _PARTY["second_gov"] = False
    title = re.sub(r"^[\u00fc\u00fd]+(?=[A-Z])|(?<![A-Za-z])\u00fd(?![a-z])|\u00fd(?=\s)", "", title or "")      # stray check-box glyphs from the PDF font
    parts = re.split(r"\s+v\.?s?\.?\s+", title or "", maxsplit=1, flags=re.I)
    if len(parts) != 2:
        return
    first, second = parts
    _PARTY["kind1"], _PARTY["kind2"] = _party_kind(first), _party_kind(second)
    _PARTY["first_gov"] = bool(re.match(r"\W*(?:united states|state of|people of|commonwealth|government)\b", first, re.I))
    _PARTY["second_gov"] = bool(re.search(r"\b(?:state of|governor|county|city of|commonwealth|attorney general|sheriff|school district|" + _STATE_NAMES + r")\b", parts[1], re.I)) and not re.search(r"\b(?:inc|llc|corp|company)\b", parts[1], re.I)
    if re.match(r"\W*(?:united states|state of|people of|commonwealth|government)\b", first, re.I):
        first, second = second, first
    elif re.search(r"\b(?:insurance|insurer|indemnity|casualty|assurance|underwriters|mortgage|bank|credit union|lending|financial services)\b", first, re.I) \
            and not re.search(r"\b(?:insurance|insurer|indemnity|casualty|assurance|underwriters|mortgage|bank|credit union|lending|financial)\b|commissioner|department|united states|secretary", second, re.I):
        first, second = second, first          # an insurer / lender suing its insured / borrower: the insured is the "claimant" for coding purposes

    def toks(t):
        ws = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z'’\-]{2,}", t)}
        ws |= {p for w in list(ws) for p in w.split("-") if len(p) >= 3}
        return ws - _STOP_TOK
    _PARTY["claim"], _PARTY["def"] = toks(first), toks(second)
    both = _PARTY["claim"] & _PARTY["def"]
    _PARTY["claim"] -= both
    _PARTY["def"] -= both


def _side(txt: str) -> int:
    t = {w.lower().rstrip("'’s").rstrip("'’") for w in re.findall(r"[A-Za-z][A-Za-z'’\-]{2,}", txt or "")}
    t |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z'’\-]{2,}", txt or "")}
    t |= {p for w in list(t) for p in w.split("-") if len(p) >= 3}
    c, d = bool(t & _PARTY["claim"]), bool(t & _PARTY["def"])
    return +1 if c and not d else -1 if d and not c else 0


def _names_party(txt: str) -> bool:
    t = {w.lower().rstrip("'’s").rstrip("'’") for w in re.findall(r"[A-Za-z][A-Za-z'’\-]{2,}", txt or "")}
    t |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z'’\-]{2,}", txt or "")}
    t |= {p for w in list(t) for p in w.split("-") if len(p) >= 3}
    return bool(t & (_PARTY["claim"] | _PARTY["def"]))


# (regex, callable(match)->+1 accepted / -1 rejected / None).  Order = priority; overlapping later matches are skipped.
def _den_motion(m):  # "denied the officers' motion for summary judgment" -> claim survives; "denied plaintiff's motion" -> rejected
    sd = _side(m.group("obj"))
    if sd:
        return -1 if sd > 0 else +1
    return -1 if re.search(CLAIMANT_WORD, m.group("obj"), re.I) else +1


def _granted_judgment(m):
    whole = m.group(0)
    prefix = whole[: re.search(r"summary judgment|judgment|motions? to dismiss", whole, re.I).start()]
    if (re.search(CLAIMANT_WORD, prefix, re.I) or _side(prefix) > 0) and "dismiss" not in whole.lower():
        return +1
    ben = re.split(r"[,;]|\s+(?:on|against|with respect|regarding|because|based|finding|concluding|holding)\b", m.group("ben") or "", maxsplit=1)[0]
    if re.match(r"\s*(?:to|for|in favor of)\b", ben, re.I) and _side(ben) > 0:
        return +1
    if re.search(r"(?:to|for|in favor of)\s+(?:the\s+)?" + CLAIMANT_WORD, ben, re.I) and not re.search(r"\b(?:her|his|their)\s+(?:former\s+|current\s+)?(?:employer|insurer|landlord|bank|lender|school|university|company|supervisor)", ben, re.I):
        return +1
    return -1


def _movant_lost(m):  # "BP sought discretionary review ..., but the district court denied the request": the movant lost below
    subj = m.group("subj")
    return -1 if (_side(subj) > 0 or re.search(CLAIMANT_WORD, subj, re.I)) else +1


_SKIP = object()      # a LOWER_EVENTS rule returning this claims its text span without recording an event (so a looser, later rule can't read it)


def _held_for(m):
    """'the district court held for Larrabee' / 'ruled in favor of the government': who won below, read from the caption sides."""
    who = m.group("who")
    sd = _side(who)
    if sd:
        return +1 if sd > 0 else -1
    if re.search(CLAIMANT_WORD, who, re.I):
        return +1
    if re.search(r"\b(?:government|united states|state|agency|defendants?|respondents?|appellees?|commission|board|secretary|city|county)\b", who, re.I):
        return -1
    return None


LOWER_EVENTS = [
    # procedural grants (to proceed by video, extend time, withdraw, substitute counsel, appear) say nothing about who won
    (re.compile(r"granted [\w'’.,& -]{0,40}?(?:motions?|requests?|leave|petitions?) (?:to|for) (?:proceed|continue|extend|extension|withdraw|substitute|appear|file|amend|reopen the record|stay|seal|unseal|expedite|consolidate|transfer|join|intervene)\b[^.;]{0,60}", re.I), lambda m: _SKIP),
    # civil: "the district court upheld the jury's verdict" keeps the plaintiff's win (a criminal verdict is read through "convicted")
    (re.compile(r"upheld the jury['’]s (?:verdict|award)", re.I), lambda m: None if re.search(r"convicted|sentenced|indict", m.string, re.I) else +1),
    # remedy-only denials (front pay, fees, interest) on a cross-appeal do not say who won the claim
    (re.compile(r"denied (?:her|his|their|its|the plaintiffs?['’]s?) (?:request|motion)s? for (?:front pay|(?:additional )?back pay|attorneys?['’]? fees|costs|prejudgment interest|equitable relief|remittitur)[^.;]{0,80}", re.I), lambda m: _SKIP),
    # a defendant's summary-judgment motion denied "on X's claim" = X's claim survives
    (re.compile(r"denied (?:the (?:defendants?|officers?|city|county)['’]?s?\s+)?(?:motion for )?summary judgment on [^.;]{0,80}?\bclaims?\b", re.I), lambda m: +1),
    # a defendant's post-verdict motion denied = the plaintiff's verdict stands
    (re.compile(r"denied (?:the |their |its |his |her )?(?:defendants?|appellants?|officials?|city|county|employer|company|insurer|government)['’]?s?['’]? (?:renewed |post-?trial )?motions? for (?:judgment as a matter of law|a new trial|remittitur|JMOL)", re.I), lambda m: +1),
    # evidentiary rulings are not the claim's outcome
    (re.compile(r"granted [^.;]{0,40}?motions? (?:to exclude|in limine)[^.;]{0,60}|(?:granted|denied) [^.;]{0,40}?motions? for a mistrial", re.I), lambda m: _SKIP),
    # interim-relief rulings say nothing about who won on the merits
    (re.compile(r"denied (?:a |the |their |its |his |her )?(?:motion (?:for|to) )?(?:a )?(?:stay|injunction) pending appeal|denied (?:a |the )?stay pending appeal", re.I), lambda m: _SKIP),
    (re.compile(r"(?:district|trial) court (?:authorized|ordered|permitted|allowed) (?:the )?(?:disclosure|release|production|unsealing)", re.I), lambda m: +1),
    (re.compile(r"(?:(?:the )?(?:district|trial) court|the court) (?:held|ruled|decided|found|entered (?:summary )?judgment|granted judgment|sided) (?:for|in favor of) (?P<who>(?:the )?[A-Z][\w'’.-]*(?: [A-Z][\w'’.-]*){0,3}|(?:the )?[a-z]+)(?=[.,;]| and\b| because| on\b|$)", re.I), _held_for),
    (re.compile(r"(?:(?:the )?(?:district|trial) court|the court) (?:ruled|held|decided|entered (?:summary )?judgment|found) in (?P<who>[A-Z][\w'’.-]*(?: [A-Z][\w'’.-]*){0,3})['’]s? favor", re.I), _held_for),
    (re.compile(r"(?:district|trial) court should have (?:granted|denied)|erred in (?:granting|denying)", re.I), lambda m: _SKIP),
    (re.compile(r"(?:district|trial) court (?:ordered|directed) (?:the )?[\w.\- ]{1,40}? to (?:produce|disclose|release|turn over)", re.I), lambda m: +1),
    # a complaint that "did not push claims across the line from conceivable to plausible" / "failed to state a plausible claim" = dismissed
    (re.compile(r"(?:the |an? )?(?:FAC|SAC|TAC|(?:first |second |third )?amended complaint|complaint)\s+did not (?:push|nudge|state|plausibly|contain)", re.I), lambda m: -1),
    (re.compile(r"(?:did not|failed to|fail to|does not|do not)\s+(?:push|nudge|state|plead|allege)[^.;]{0,80}(?:across the line from conceivable to plausible|a plausible claim|plausible (?:claim|entitlement))", re.I), lambda m: -1),
    # post-trial: "denied both motions and awarded Doe attorney fees" = the verdict for the claimant stands
    (re.compile(r"denied (?:both|all|the|its|their)(?: post-?trial)? motions? and awarded [A-Z][\w.'’-]* (?:reasonable |her |his )?(?:attorney|costs|fees)", re.I), lambda m: +1),
    # habeas: "The district court granted Bolden's petition"
    (re.compile(r"(?:district|federal) court granted [A-Z][\w.'’ -]{1,40}?['’]s (?:habeas |amended |\u00a7 ?2254 |2254 )?petition", re.I), lambda m: +1),
    (re.compile(r"(?:held|holding|concluded|ruled) that [^.;]{0,50}abrogated (?:the )?(?:states?['’]? )?(?:sovereign |eleventh amendment )?immunity|rejected [^.;]{0,40}(?:sovereign|eleventh amendment) immunity", re.I), lambda m: +1),
    (re.compile(r"denied (?:the |an? )?[\w.&,\- ]{1,40}?['’]s? motion to dismiss(?![^.;]{0,100}\b(?:indictment|charges?|counts? (?:one|two|three|four|five|\d+)|information|petition|habeas|conviction)\b)|denied [\w.&’' ]{0,30}motion[^.;]{0,80}(?:sovereign|immunity)|granted (?:the )?(?:[\w.§\-]+ ){0,3}?(?:habeas )?(?:relief|the (?:habeas )?petition|the writ)\b(?![^.;]{0,20}\bin part)(?<!partial relief)", re.I), lambda m: +1),
    (re.compile(r"(?:jury )?convicted|ordered[^.;]{0,50}(?:forfeiture|restitution)|forfeiture money judgment|(?:forfeiture|restitution) (?:order|judgment)|entered (?:a )?(?:money )?judgment[^.;]{0,40}forfeiture|\bsentenced\b", re.I), lambda m: -1),
    (re.compile(r"dismissed the (?:indictment|charges?|information)|successfully moved to dismiss the (?:indictment|charges?)", re.I), lambda m: +1),
    (re.compile(r"(?:granted|entered|ordered) (?:\w+ ){0,3}?(?:judgment of acquittal|acquittal)|Rule 29[^.;]{0,80}(?:granted|acquit|overturn|set aside)|(?:set aside|vacated|overturned) the (?:jury['’]s? )?(?:verdict|conviction)", re.I), lambda m: +1),
    (re.compile(r"reopened the case|vacated the (?:arbitrat\w+(?:['’]s)? )?(?:award|order)|set aside the arbitrat\w+ award", re.I), lambda m: +1),
    (re.compile(r"(?:confirmed|enforced) the arbitrat\w+(?:['’]s)? award", re.I), lambda m: -1),
    (re.compile(r"denied (?:\w+ ){0,4}?motions? to intervene|(?:refused|declined) to (?:let|allow|permit) [^.;]{0,60}intervene", re.I), lambda m: -1),
    (re.compile(r"granted (?:\w+ ){0,4}?motions? to intervene", re.I), lambda m: +1),
    (re.compile(r"(?P<subj>[A-Z][\w.&’' -]{1,40}?) (?:unsuccessfully )?sought [^.;]{0,80}review[^.;]{0,120}?,? but the (?:district )?court denied", re.I), _movant_lost),
    (re.compile(r"granted [^.;]{0,40}?(?:motion (?:for|to)|request for) (?:conditional )?(?:class )?certif(?:y|ication)|granted (?:conditional )?certification", re.I), lambda m: +1),
    (re.compile(r"granted (?:\w+ ){0,3}qualified immunity", re.I), lambda m: -1),
    (re.compile(r"(?:let|allow(?:ed)?|permit(?:ted)?) [^.;]{0,60}?(?:claims?|suit|case|action)[^.;]{0,20}?(?:to )?(?:proceed|go forward)", re.I), lambda m: +1),
    (re.compile(r"ruled for the plaintiffs|(?:jury|verdict)[^.]{0,40}award(?:ed|ing) [^.]{0,60}(?:to|for) (?:the )?(?:family|estate|plaintiffs?|survivors|heirs)|awarding [^.]{0,40}damages to the family|"
                r"in favor of [^.]{0,120}\(collectively,? [“\"]?Plaintiffs|judgment[^.]{0,30}against (?:the )?defendants?\b|injunction and (?:final )?judgment against", re.I), lambda m: +1),
    (re.compile(r"denied (?:\w+ ){0,3}qualified immunity", re.I), lambda m: +1),
    (re.compile(r"granting (?:a |the )?(?:\w+ ){0,2}motion to (?:compel|enforce)(?! arbitration)|granted (?:the |a )?(?:[\w'’-]+ ){0,3}motion to (?:compel|enforce)(?! arbitration)", re.I), lambda m: +1),
    (re.compile(r"(?:district court|trial court) (?:held|found|concluded|ruled) that (?:(?!supervised release|probation|sentenc|revocation)[^.;]){0,200}(?<!not )(?<!never )\b(?:violated|deliberately indifferent|unconstitutional|expressly preempts|preempts|preempted)\b", re.I), lambda m: None if re.search(r"supervised release|probation|revocation", m.string, re.I) else +1),
    (re.compile(r"upheld (?:both |all |each of |the |their |plaintiffs?['’]s? |petitioners?['’]s? )+(?:\w+ )?(?:claims?|challenges?)\b", re.I), lambda m: +1),
    (re.compile(r"(?P<obj>(?:the )?[\w'’. -]{2,60}?) moved for (?:summary judgment|judgment on the pleadings|dismissal),? and the (?:district|trial) court denied (?:their|the|that|his|her|its)\d* motion", re.I), _den_motion),
    (re.compile(r"denied (?:the )?(?:summary judgment|judgment on the pleadings) (?:to|for|as to) (?P<obj>[^,.;]{0,40})", re.I), _den_motion),
    (re.compile(r"denied (?:each of |both |two |all )?(?P<obj>[\w'’. -]{0,40}?)(?:motions?|requests?) (?:by |of |from )?(?P<o2>[\w'’. -]{0,40}?) ?(?:to decertify|for decertification)", re.I), lambda m: _den_motion(type("M", (), {"group": lambda self, k: (m.group("obj") + " " + m.group("o2"))})())),
    (re.compile(r"denied each of (?P<obj>[\w'’. -]{2,40}?)['’]s motions", re.I), _den_motion),
    (re.compile(r"denied (?P<obj>[^,.;]{0,60}?)(?:motions? to quash|motions? to dismiss|motions? for (?:summary judgment|judgment as a matter of law|"
                r"judgment on the pleadings|a new trial)|qualified immunity)(?P<rest>[^.;]{0,100})", re.I),
     lambda m: -1 if re.search(r"indictment|\bcounts? (?:one|two|three|four|five|\d+)\b", m.group("rest"), re.I) else _den_motion(m)),
    (re.compile(r"granted (?:the |a |an )?(?:[\w'’-]+ ){0,3}?(?:summary judgment|judgment on the pleadings|motions? to dismiss|"
                r"judgment as a matter of law)(?P<ben>[^.;]{0,50})", re.I), _granted_judgment),
    (re.compile(r"granted (?:the |a |an )?(?:[\w'’-]+ ){0,3}?(?:preliminary injunction|permanent injunction|injunction|"
                r"motions? to suppress|habeas (?:relief|petition|corpus)|petition for (?:a )?writ|(?<!partial )(?<!partially )relief|class certification|"
                r"stay|petition)", re.I), lambda m: +1),
    (re.compile(r"denial of (?:the |its |his |her |their |defendants'? |the (?:officers?|defendants?)'? )?(?:motion[^.;]{0,40}?)?qualified immunity|"
                r"denial of (?:summary judgment|(?:a |the )?motion for summary judgment) (?:to|for|as to) (?:the )?(?:defendants?|officers?|deputy|sheriff)", re.I), lambda m: +1),
    (re.compile(r"granted (?:the |a )?(?P<obj>[\w'’.,& -]{2,50}?) motions?\b(?! to dismiss| for summary| to suppress)", re.I), lambda m: (_side(m.group("obj")) or None)),
    (re.compile(r"ordered (?:a |the )?(?:new|second) trial|granted [^.;]{0,40}new trial|suppression order|order suppressing", re.I), lambda m: +1),
    (re.compile(r"granted (?:him |her |them |the (?:defendant|petitioner|prisoner|movant) )?(?:compassionate )?release|issued (?:a |an |the |its |their )?(?:preliminary |permanent )?injunction", re.I), lambda m: +1),
    (re.compile(r"granted (?:[\w'’-]+ ){0,3}?motion for (?:compassionate )?release|granted [^.;]{0,30}compassionate release", re.I), lambda m: +1),
    (re.compile(r"defense verdict|verdict (?:for|in favor of) (?:the )?defendants?\b", re.I), lambda m: -1),
    (re.compile(r"verdict (?:for|in favor of) (?:the )?(?P<obj>[\w'’. -]{2,40})", re.I), lambda m: (_side(m.group("obj")) or None)),
    (re.compile(r"denied (?P<obj>[\w'’. -]{2,40}?) summary judgment", re.I), _den_motion),
    (re.compile(r"(?:preliminarily |permanently )?enjoined|entered (?:a |an )?(?:preliminary |permanent )?injunction|suppressed|"
                r"certified (?:the |a )?class(?:es)?|certified in both|vacated (?:the|an?) (?:approval|rule|order|decision|permit|action)|set aside|"
                r"declared [^.;]{0,40}(?:unconstitutional|unlawful|invalid)|held [^.;]{0,40}unconstitutional|"
                r"ruled (?:in favor of|for) (?:the )?(?:plaintiffs?|petitioners?|claimants?|class)|"
                r"entered judgment (?:for|in favor of) (?:the )?(?:plaintiffs?|petitioners?|claimants?)|"
                r"verdict (?:for|in favor of) (?:the )?(?:plaintiffs?|petitioners?)|awarded (?:damages|relief)|awarded (?:him|her|them|the plaintiffs?) \$|"
                r"ordered new (?:districts|maps)|agreed with (?:the )?(?:plaintiffs?|petitioners?)|\bagreed\b\.?$", re.I), lambda m: +1),
    (re.compile(r"(?:ruled|entered judgment|returned a verdict|found|sided) (?:in favor of|for|with) (?P<b>[A-Z][\w'’-]+)", re.U), lambda m: (+1 if _side(m.group("b")) > 0 else -1 if _side(m.group("b")) < 0 else None)),
    (re.compile(r"dismissed\b|(?<!['’]s )denied\b|upheld|sustained|rejected (?:the|his|her|their) (?:challenge|claims?)|"
                r"(?:ruled|entered judgment|returned a verdict) (?:in favor of|for) (?:the )?(?!plaintiff|petitioner|claimant|class)[\w]+|"
                r"found no violation|\bconvicted\b", re.I), lambda m: -1),
]

def _appellant_by_argument(sents) -> int:
    pre = _appellant_in_this_appeal(sents)
    return pre if pre else _appellant_by_argument0(sents)


def _appellant_in_this_appeal(sents) -> int:
    """'In this appeal, Alabama argues that states are immune...': the party that argues on appeal lost below (the district court 'rejected that argument')."""
    votes = 0
    for s_ in sents:
        m = re.search(r"^(?:in|on) (?:this )?appeal,? (?P<subj>[^.]{2,60}?)\b(?:argues?|argued|contends?|contended|challenges?|challenged)\b", s_, re.I)
        if m and _side(m.group("subj")):
            votes += -_side(m.group("subj"))
    return (votes > 0) - (votes < 0)


def _appellant_by_argument0(sents) -> int:
    """'Curaden AG and Curaden USA argue that the district court erroneously found...' : the arguing side is the appellant; it lost below."""
    votes = 0
    for s_ in sents:
        m = re.search(r"^(?P<subj>[^.]{2,80}?)\b(?:argues?|argued|contends?|contended|challenges?|challenged)\b[^.]{0,120}\b(?:district court|trial court)\b[^.]{0,40}\b(?:erred|erroneous|improper|abused|applied the wrong|misappl\w+|incorrect\w*)", s_, re.I)
        if m:
            votes += -_side(m.group("subj"))        # appellant = defendant (-1) => claimant won below (+1)
    return (votes > 0) - (votes < 0)


# sentence-level "who appealed" cues (the loser below is the appellant)
GOV_APPEALED = re.compile(r"\b(?:the )?(?:government|state|united states|city|county|board|officers?|deputy|deputies|sheriff|detective|trooper|officials?|school district|"
                          r"university|employer|agency|commission|secretary|attorney general|service|epa|corps|department|bureau|federal defendants|warden|respondent|commissioner)\b[^.;,]{0,30}\b(?-i:appeal(?:s|ed))\b", re.I)
GOV_APPEALED = re.compile(GOV_APPEALED.pattern + r"|\bdefendants?\b[^.]{0,160}\bin (?:his|her|their) official capacit[^.]{0,260}\b(?-i:appeal)s? (?:a|the) (?:decision|judgment|order|ruling)|\bDefendants?-Appellants?\b[^.]{0,260}\bask(?:s)? this court to reverse|\b(?:warden|government|state|united states|city|county|officers?|sheriff|secretary|commissioner|respondent)['’]s (?:interlocutory )?appeal\b", re.I)   # lowercase verb only: "Board of Veterans' Appeals" is a court name
CLAIMANT_APPEALED = re.compile(r"\b(?:plaintiffs?|petitioners?|claimants?)(?:-appellants?)?\b[^.;,]{0,30}\bappeal(?:s|ed)\b", re.I)

_AFF = re.compile(r"\b(?:affirmed|affirming)\b|\b(?:and|thus|therefore|so|we) affirm\b|\bupheld (?:the )?(?:district court|dismissal|denial|judgment|decision|ruling|conviction|sentence|bia|board)|dismissed (?:the|this|his|her|their|[\w.\-]+['’]s?) (?:cross-)?appeal", re.I)
_REV = re.compile(r"\b(?:reversed|reversing|vacated|vacating|overturned|set aside)\b|"
                  r"district court (?:erred|abused its discretion|improperly|incorrectly)", re.I)
_REM = re.compile(r"\bremanded\b", re.I)
_PET_GRANT = re.compile(r"granted (?:the |a |an |their |his |her |petitioner'?s? |(?:[\w.\-]+ ){0,3}[\w.\-]+(?:['’]s|s['’]) (?:[\w.\-]+ )?)?petitions?\b(?: for review)?", re.I)
_PET_DENY = re.compile(r"(?:denied|dismissed) (?:the |a |an |their |his |her |petitioner'?s? |(?:[\w.\-]+ ){0,3}[\w.\-]+(?:['’]s|s['’]) (?:[\w.\-]+ )?)?petitions?\b(?: for review)?", re.I)
_MIXED = re.compile(r"(?:affirmed|reversed|vacated)\s+(?:it\s+)?in part|in part,? and (?:affirmed|reversed|vacated)|\b(?:but|and) otherwise affirm", re.I)

# holding signals, evaluated only on appellate sentences: (regex, polarity for the CLAIMANT, weight, negation_flips)
HOLDING = [(re.compile(rx, re.I), pol, w, neg) for rx, pol, w, neg in [
    (r"(?:remanded|vacated)[^.]{0,120}instructions to (?:apply|impose|increase|reinstate)[^.]{0,60}(?:enhancement|sentence|conviction)", -1, 3, False),
    (r"(?:granted|granting) (?:the board's )?(?:cross-)?(?:application for )?enforcement|enforced the (?:board's )?order", +1, 2, False),
    (r"(?:denied|declined to enforce|refused to enforce)(?: the board's)? (?:cross-)?(?:application for )?enforcement", -1, 2, False),
    (r"entitled to qualified immunity|qualified immunity (?:barred|bars|applies|shields|protects)", -1, 1.5, True),
    (r"clearly established", +1, 1.5, True),
    (r"CLEARLYUNEST", -1, 1.5, False),
    (r"genuine (?:dispute|issue) of (?:material )?fact|reasonable jury could|triable", +1, 1.5, True),
    (r"inconsistent with (?:the )?(?:§ ?1983|section 1983|federal law|the constitution)|(?:preempted|displaced) by (?:§ ?1983|federal law)", +1, 1.5, False),
    (r"(?:denied|deny) (?:\w+ ){0,2}relief on the merits|(?:denied|affirmed the denial of) (?:the |his |her )?(?:habeas )?petition", -1, 2, False),
    (r"remanded[^.;]{0,60}evidentiary hearing", +1, 2, False),
    (r"(?:vacated|remanded)[^.]{0,140}(?:sentence him|sentence her|resentenc\w+)[^.]{0,60}under (?:the )?(?:version|law|statute)[^.]{0,60}(?:pre-?dates?|before|prior to)", -1, 3, False),
    (r"no reasonable jury", -1, 1.5, False),
    (r"(?:plausibly|sufficiently|adequately) alleged|stated an? (?:\w+ )?claim", +1, 1.5, True),
    (r"(?<!un)likely to (?:succeed|prevail)", +1, 1.5, False), (r"unlikely to succeed", -1, 1.5, False),
    (r"unconstitutional", +1, 1.5, True), (r"\bviolat(?:ed|es|ing) (?:the |a |an |his |her |their |both |plaintiffs'? |petitioner'?s? )?(?:[\w'’-]+ ){0,3}?(?:amendment|clause|act\b|constitution|due process|rights?\b|title \w+|statute|law\b)", +1, 1.0, True),
    (r"\bpreempt(?:ed|s)\b", +1, 1.0, True),
    (r"(?:not|no) (?:narrowly tailored|neutral)|not neutral", +1, 1.5, False),
    (r"no historical analogue|lacks? a historical analogue", +1, 1.5, False),
    (r"(?:consistent with|fits? within|within) (?:the )?(?:nation's |our )?(?:historical )?tradition", -1, 1.5, True),
    (r"survives? (?:rational basis|intermediate|strict)|rationally related|rational basis review", -1, 1.0, False),
    (r"substantial evidence (?:does not|did not|doesn't) support|not supported by substantial evidence", +1, 1.5, False),
    (r"substantial evidence supports?", -1, 1.5, False),
    (r"(?:bia|agency|board|alj|commissioner|forest service|commission) (?:failed|erred|did not adequately)", +1, 1.0, False),
    (r"failed to (?:adequately )?consider|environmental review was inadequate|inadequate", +1, 1.0, False),
    (r"(?:plaintiffs?|petitioner|claimant|appellant|employees|landowners|she|he) failed to", -1, 1.0, False),
    (r"exceeded (?:its|the agency's) (?:statutory )?authority|lacked (?:statutory )?authority", +1, 1.5, False),
    (r"compel(?:led|s)? (?:the professor's |her |his )?speech|would compel", +1, 1.0, False),
    (r"substantial burden|burdened (?:the )?(?:free exercise|religion)", +1, 1.5, False),
    (r"prejudiced", +1, 1.0, True),
    (r"(?:lacked|without|no) probable cause|lacked reasonable suspicion", +1, 1.5, False),
    (r"(?:had|have|has|supported by) probable cause", -1, 1.0, False),
    (r"REJECTEDGOVARG", +1, 1.5, False),
    (r"arbitrary and capricious", +1, 1.5, True),
    (r"lack(?:s|ed)? (?:article iii )?standing|(?:did|do|does) not have (?:article iii )?standing|no article iii standing|(?:instructions|direction) to dismiss for lack of (?:article iii )?standing", -1, 3.0, False),
    (r"(?:does|did|do) not (?:offend|violate|infringe)[^.;]{0,30}(?:second|first|fourth|fifth|sixth|eighth|fourteenth) amendment", -1, 2.5, False),
    (r"(?:does|do) not subject [^.;]{0,60}to liability", -1, 2.5, False),
    (r"remanded (?:the (?:case|matter) )?(?:with instructions )?(?:for|to) (?:the )?(?:entry of )?(?:an? )?(?:order )?vacat(?:e|ing)(?: the)?", +1, 4.0, False),
    (r"(?:evidence|record) (?:supported|supports) (?:each|every|all) element|(?:verdict|conviction) should (?:therefore )?be reinstated|reinstat(?:e|ed|ing) the (?:jury['’]s? )?(?:verdict|conviction)", -1, 2.0, False),
    (r"(?:has|had|have) standing", +1, 1.0, True), (r"lacked? standing|no standing", -1, 1.0, False),
    (r"lacked? jurisdiction|without jurisdiction|not have jurisdiction", -1, 1.0, False),
    (r"time-barred|barred by|statute of limitations", -1, 1.0, False),
    (r"harmless", -1, 1.0, False), (r"(?:was|is) not material", -1, 1.5, False),
    (r"no (?:private )?right of action|not provide a private right of action", -1, 1.5, False),
    (r"no compensable property interest|not (?:a )?(?:compensable|cognizable)", -1, 1.5, False),
    (r"(?:were|are|was|is) exempt", -1, 1.5, False),
    (r"(?<!un)enforceable", +1, 1.5, True),
    (r"individual (?:questions|issues)[^.]{0,40}predominat", -1, 1.5, False),
    (r"construed (?:strictly )?against the insurer|in favor of the insured", +1, 1.5, False),
    (r"protected (?:speech|activity|protest)", +1, 1.5, True),
    (r"concrete harm", +1, 1.0, False),
    (r"unreasonable application", +1, 1.0, True),
    (r"rejected (?:the |their |his |her |its )?(?:[\w'’]+ )?(?:challenge|claims?|arguments?)|(?:challenge|claim) fails", -1, 2.0, False),
    (r"granted (?:qualified )?immunity|immune from suit", -1, 2.5, True),
    (r"denied (?:the )?(?:state's |government's |defendants'? )?motion (?:for|to) (?:a )?stay", +1, 2.0, False),
    (r"granted [^.;]{0,40}motion to stay|stayed the (?:preliminary )?injunction|stay of the (?:district court's )?(?:preliminary )?injunction", -1, 1.5, False),
    (r"no (?:reversible |plain )error", -1, 1.0, False),   # (not "did not abuse its discretion": its meaning depends on who won below)
    (r"entitled to (?:relief|asylum|habeas|benefits|damages)", +1, 1.0, True),
    (r"(?:was|were|is|are) eligible", +1, 1.0, True),
    (r"sustained (?:the )?(?:statute|law|ordinance|rule|policy|regulation|conviction)", -1, 2.0, False),
]]

_ARGUING = re.compile(r"\b(?:argu(?:ed|es|ing)|alleg(?:ed|es|ing)|claim(?:ed|s|ing)|contend(?:ed|s|ing)|asserted|asserts|asked)\b(?: that)?[^.;]*", re.I)
_NEG = re.compile(r"\b(?:not|never|no|cannot|neither|nor|without|rejected|declined|reject|rejects|failed|fails|fail)\b[^.;]{0,25}$|n't\b[^.;]{0,25}$", re.I)

PROCEDURAL = re.compile(r"lack(?:s|ed)? (?:of )?(?:subject[- ]matter )?jurisdiction|lack(?:s|ed)? (?:of )?standing|\bstanding\b|time-barred|"
                        r"statute of limitations|\bmoot|\bripe|abstention|failed to exhaust|exhaustion|procedurally (?:barred|defaulted)|"
                        r"discretionary determination", re.I)


@dataclass
class FateResult:
    claim_succeeded: Optional[bool]
    confidence: float
    disposition: str  # affirm | reverse | petition_granted | petition_denied | mixed | unknown
    lower_fate: str   # accepted | rejected | unknown
    notes: list


def _negated(sent: str, pos: int) -> bool:
    return bool(_NEG.search(sent[max(0, pos - 40):pos]))


_NOMINAL = [(r"\b(?:the )?grant of\b", "granted"), (r"\b(?:the )?denial of\b", "denied"), (r"\b(?:the )?dismissal of\b", "dismissed"),
            (r"\b(?:order|decision|ruling)\s+granting\b", "court granted"), (r"\b(?:order|decision|ruling)\s+denying\b", "court denied"),
            (r"\b(?:order|decision|ruling)\s+dismissing\b", "court dismissed")]


def _norm_event(sent: str) -> str:
    """'appeals the district court's order granting summary judgment' -> '... district court's court granted summary judgment' so one set of event patterns applies."""
    for rx, rep_ in _NOMINAL:
        sent = re.sub(rx, rep_, sent, flags=re.I)
    return re.sub(r"\b(?:denied|declined|refused)\b (?:to apply )?(?:\w+ )?deference\b", " ", sent, flags=re.I)


_CLEAN_FINAL = re.compile(r"^\W*(?:(?:Conclusion|Accordingly|Thus|Therefore|For (?:these|the foregoing) reasons)[,.]?\s*)*The court (?:therefore |accordingly )?(?:affirmed|reversed)(?: the (?:district court['’]s |agency['’]s |board['’]s )?(?:judgment|decision|order|dismissal|denial|ruling|sentence|conviction)s?)?\.?\W*$", re.I)


def _drop_background_dispositions(text: str) -> str:
    """The summary's last appellate sentence is a plain 'The court affirmed the district court's judgment.' -- earlier, lower-case-led appellate fragments
    ('the court affirmed the conviction but vacated the sentence', a PRIOR appeal retold in the background section) must not turn it into a split ruling."""
    sents = split_sentences(text)
    app_idx = [i for i, x in enumerate(sents) if APPELLATE.search(x)]
    if len(app_idx) < 2 or not _CLEAN_FINAL.match(sents[app_idx[-1]].strip()) or not sents[app_idx[-1]].strip()[:1].isupper() and not re.match(r"\W*(?:Conclusion|Accordingly)", sents[app_idx[-1]]):
        return text
    frag = re.compile(r"(?:(?<=[.!?] )|^)the court (?:previously )?(?:affirmed|vacated|reversed|remanded)\b[^.]*\.(?= |$)")      # case-sensitive: lower-case 'the'
    out, changed = [], False
    for i, x in enumerate(sents):
        if i in app_idx[:-1] and frag.search(x):
            x2 = frag.sub(" ", x)
            changed = changed or x2 != x
            x = x2
        out.append(x)
    return " ".join(out) if changed else text


def analyze_fate(text: str, issue_id: Optional[str], mixed_as_reversal: bool = False) -> FateResult:
    text = _drop_background_dispositions(text)
    if re.search(r"\bgranted the (?:cross-appeal|cross appeal) of the (?:United States|government|state|city|county|defendants?)\b|\bgranted the (?:government|state|city|county|defendants?)['’]s cross-appeal", text, re.I) \
            and re.search(r"\b(?:reversed|vacated)\b[^.]{0,120}\b(?:liability|judgment|damages|verdict)\b", text, re.I):
        # the defendant's cross-appeal succeeded in reversing a liability finding/judgment the plaintiff had won below (any parts the plaintiff lost were affirmed)
        return FateResult(False, 0.6, "reverse", "accepted", ["defendant's cross-appeal granted: liability judgment reversed; the rest affirmed"])
    r = _analyze_fate(text, issue_id)
    if r.disposition == "mixed" and mixed_as_reversal:
        # Contested ruling that affirmed one part and reversed another.  Rule of thumb (user's): go by the part reversed -- the majority sided with
        # the appellant there and the dissent (whatever it wanted) opposed that.  Re-run the fate logic with the dispositions collapsed to "reversed".
        sents = split_sentences(text)
        changed = False
        for i, x in enumerate(sents):
            if (APPELLATE.search(x) and re.search(r"\b(?:reversed|vacated|reversing|vacating)\b", x, re.I) and (_MIXED.search(x) or _AFF.search(x) or re.search(r"\bin part\b", x, re.I))) or re.search(r"\b(?:but|and) otherwise affirm", x, re.I):
                sents[i] = "The court reversed."
                changed = True
        for i, x in enumerate(sents):                       # "... but otherwise affirm" inside a longer sentence: replace just that clause, keep the lower-court sentence
            if re.search(r"\b(?:but|and) otherwise affirm", x, re.I) and x != "The court reversed.":
                sents[i] = re.sub(r"(?:the court (?:now )?)?\b(?:vacate|reverse)\w*\b[^;]{0,250}?\b(?:but|and) otherwise affirm\w*\.?|[^.]{0,200}\b(?:but|and) otherwise affirm\w*\.?", "The court reversed.", x, count=1, flags=re.I)
                changed = True
        if changed:
            for i, x in enumerate(sents):                   # only the reversed part counts: drop the other appellate affirmances
                if x != "The court reversed." and APPELLATE.search(x) and _AFF.search(x) and not re.search(r"\b(?:reversed|vacated)\b", x, re.I):
                    sents[i] = " "
            r2 = _analyze_fate(" ".join(sents), issue_id)
            if r2.claim_succeeded is False and r2.lower_fate == "accepted" and any(
                    APPELLATE.search(x) and re.search(r"\bheld that[^.]{0,200}(?:due process|the constitution|the statute|the act) requires? the (?:- \d+ - )?government to\b", x, re.I) for x in split_sentences(text)):
                r2.claim_succeeded = True       # the majority's principal holding (government bears the burden) is the claimant's win; the reversed part only trims the remedy
                r2.notes.append("contested in-part ruling: the core holding against the government stands; the reversed part only narrows the remedy")
                return r2
            if r2.claim_succeeded is False and any(APPELLATE.search(x) and re.search(r"\b(?:vacated|reversed)\b[^.]{0,60}\b(?:convictions?|guilty plea)\b", x, re.I) for x in split_sentences(text)):
                r2.claim_succeeded = True     # a conviction was vacated: the defendant won, whatever else was affirmed
                r2.notes.append("contested in-part ruling: a conviction was vacated")
            if r2.claim_succeeded is not None:
                r2.confidence = round(r2.confidence * 0.6, 3)
                r2.notes.append("contested affirm-in-part/reverse-in-part: coded by the part reversed")
                return r2
    return r


def _analyze_fate(text: str, issue_id: Optional[str]) -> FateResult:
    sents = split_sentences(text)
    app = [s for s in sents if APPELLATE.search(s)]
    # reported arguments ("he argued the court should have suppressed...") are not lower-court events
    low = [_norm_event(_ARGUING.sub(" ", s)) for s in sents if not APPELLATE.search(s) and (LOWER_AGENT.search(s[:90]) or re.search(r"appeals? the district court|\b(?:district|trial|bankruptcy) court (?:also |then |ultimately )?(?:granted|denied|dismissed|entered|certified|issued|ruled|held|found|concluded)\b", s, re.I))]
    low = [s for s in low if not re.search(r"\bexcept\b|not the subject of this appeal|not (?:at issue|before us|challenged)|in part\b", s, re.I)
           or re.search(r"granted summary judgment (?:on|as to) all (?:the )?claims except", s, re.I)]   # "...except the excessive-force claims": those survive and are what is on appeal
    if re.search(r"qualified immunity", text, re.I):
        low = [re.sub(r"\bdenied (?:his|her|its|their) motion\b", "denied qualified immunity", x) for x in low]      # in a QI case the movant is the officer
    low = [x for x in low if not re.search(r"\b(?:panel of this court|this court (?:affirmed|dismissed|held|reversed|vacated)|en banc court)\b", x, re.I)]    # earlier appeals in the same case are not the lower court
    low = [re.sub(r"\b(?:under|in|see|citing|per|pursuant to)\s+(?:[A-Z][\w.'’-]*\s+){1,5}v\.\s[^;]{0,90}?\(\d{4}\)", " ", s) for s in low]      # a trailing authority ("...a hearing under Faretta v. California, 422 U.S. 806 (1975)") is not a quoted ruling
    low = [s for s in low if not re.search(r"\bF\.\s?(?:Supp|\dd|App)|\b[A-Z][a-z]+\.? \d{4}\)|\(\d{4}\)|\bU\.S\. \d+", s)]      # a sentence quoting another case's ruling
    notes: list[str] = []

    # --- appellate disposition
    app_text = " ".join(app)
    if _MIXED.search(app_text) or re.search(r"\b(?:but|and) otherwise affirm", text, re.I) or re.search(r"\b(?:granted|denied)\b[^.;]{0,60}\bin part\b[^.;]{0,30}\b(?:and|but)\b[^.;]{0,20}\b(?:denied|granted)\b|granted in part", re.sub(r"[^.]*\b(?:previously|earlier|motions? panel|prior panel)\b[^.]*\.", " ", app_text), re.I):
        return FateResult(None, 0.0, "mixed", "unknown", ["disposition is mixed (in part)"])
    if re.search(r"(?:vacated|reversed)[^.;]{0,120}remanded[^.;]{0,40}(?:for further consideration )?in light of|remanded[^.;]{0,60}(?:for|to) (?:the district court to )?(?:consider|assess|determine|reexamine)[^.;]{0,50}(?:harmless|in the first instance)|remanded (?:for|to) [^.;]{0,40}harmlessness|on remand[^.;]{0,80}harmless|assesses? the harmlessness", app_text, re.I) and not re.search(r"remanded with instructions to (?:enter|grant|dismiss|deny)", app_text, re.I):
        return FateResult(None, 0.0, "remand", "unknown", ["vacated/remanded for reconsideration or a harmlessness inquiry: no winner yet"])
    if re.search(r"dismissed (?:this|the) appeal[^.]{0,80}remanded|\baffirmed\b[^.;]{0,80}\bremanded\b[^.;]{0,40}remaining (?:claims|issues)|\bobjectors?\b[^.]{0,200}\bsettlement\b|\bsettlement\b[^.]{0,200}\bobjectors?\b", app_text + " " + text, re.I):
        return FateResult(None, 0.0, "mixed", "unknown", ["appeal dismissed / partial affirmance / class-settlement approval: no clear winner"])
    if re.search(r"\baffirmed\b[^.]{0,80}\b(?:legal|damages|penalty|monetary|[a-z]+) claims?\b.*\bremanded (?:the )?[\w -]{0,30}claims?\b", app_text, re.I | re.S) and re.search(r"\bremanded (?:the )?[\w -]{0,30}claims?\b", app_text, re.I):
        return FateResult(None, 0.0, "mixed", "unknown", ["affirmed dismissal of some claims, remanded others: no clear winner"])
    if re.search(r"remanded (?:to the district court )?with instructions to dismiss[^.;]{0,60}for lack of (?:subject[- ]matter )?jurisdiction", app_text, re.I):
        return FateResult(None, 0.0, "jurisdictional", "unknown", ["dismissed for lack of jurisdiction: no merits winner"])
    if re.search(r"\b(?:as|is|was|became|been|now) moot\b", app_text, re.I):
        return FateResult(None, 0.0, "moot", "unknown", ["resolved as moot; no outcome for either side"])
    if re.search(r"rehearing en banc|previous decision and judgment|this case is restored to the docket|vacat\w+ (?:the|its) (?:previous|prior|panel) (?:opinion|decision)", app_text, re.I):
        return FateResult(None, 0.0, "order", "unknown", ["rehearing / procedural order, not a merits ruling"])
    rev_text = re.sub(r"(?:(?:reversed|reverse|reverses|vacated|granted (?:a )?petitions?(?: for review)?) (?:only )?(?:when|if|unless|where)\b[^.]{0,80}|no (?:error|abuse|basis|ground)[^.]{0,60}(?:vacat|revers)\w*|likelihood of success|unlikely|failed to (?:show|demonstrate)|(?:has|had|have) not shown|did not|not shown)[^.]*", " ", app_text, flags=re.I)
    aff, rev = bool(_AFF.search(app_text)), bool(_REV.search(rev_text))
    if rev and aff is False and re.search(r"reversed[^.;]{0,40}vacated|vacated[^.;]{0,40}reversed", app_text, re.I) and re.search(r"remanded for (?:further|additional)", app_text, re.I) \
            and issue_id not in ("criminal", "death_penalty"):
        return FateResult(None, 0.0, "mixed", "unknown", ["reversed and vacated in part, remanded for further proceedings: no final winner"])
    mm = re.search(r"\bdenied (?:an? |the |its |their |his |her )?(?:emergency |temporary )?(?:motion|request|application)[^.]{0,30}(?:injunction|stay)|denied the request for (?:a |an )?(?:temporary )?stay", app_text, re.I)
    rem = bool(_REM.search(app_text))
    _pt = re.sub(r"(?:granted|denied|dismissed) [^.;]{0,50}?petitions? for (?:panel |en banc )?(?:re-?hearing|reconsideration)(?: en banc)?", " ", app_text, flags=re.I)      # a rehearing petition is not the petition for review / habeas petition
    pet_g, pet_d = bool(_PET_GRANT.search(_pt)), bool(_PET_DENY.search(_pt))
    if aff and rev:
        return FateResult(None, 0.0, "mixed", "unknown", ["affirmed one ruling and reversed another"])
    if pet_g and pet_d:
        return FateResult(None, 0.0, "mixed", "unknown", ["petition granted and denied"])

    # --- lower court fate of the claim: last event wins; "who appealed" cues are the fallback
    for s in app:                                   # "reversed the district court's denial of qualified immunity" -> what the lower court did
        for m in re.finditer(r"(?:affirmed|reversed|vacated|upheld)[^.;]{0,30}?(?:court|agency|board)?['’]s\s+(denial|grant|dismissal|entry)\s+of\s+(?:(?:the|a|an)\s+)?([^,.;]{3,100})", s, re.I):
            low.append("The district court " + {"denial": "denied", "grant": "granted", "dismissal": "dismissed", "entry": "entered"}[m.group(1).lower()] + " " + re.split(r"\s+and\s+(?:denied|remanded|rendered|dismissed|held|concluded|affirmed)\b", m.group(2))[0] + ".")
        for m in re.finditer(r"(?:reversed|vacated|reversing)[^.;]{0,160}?,\s*the denial of ([^,.;]{3,100})|(?:reversed|vacated|reversing)[^.;]{0,60}?(?<!entry of an )(?<!entry of the )\border denying ([^,.;]{3,100})", s, re.I):
            low.append("The district court denied " + re.split(r"\s+and\s+(?:compelling|denied|remanded|rendered|dismissed)\b", (m.group(1) or m.group(2)))[0] + ".")
        for m in re.finditer(r"(?:affirmed|upheld) (?:a|the) jury (?:verdict|award)[^.;]{0,20}?(awarding|in favor of|for)\s+([^.;]{0,80})", s, re.I):
            low.append(f"The jury awarded damages to the plaintiffs ({m.group(2)}).")          # plaintiffs won the verdict below
        for m in re.finditer(r"affirmed the (?:decision|judgment|ruling) of the district court with instructions to enter judgment in favor of", s, re.I):
            low.append("The district court ruled for the plaintiffs: entered judgment in their favor.")
        for m in re.finditer(r"(?:affirmed|agreed with|upheld) the district court['’]s (?:judgment|holding|ruling|conclusion) that ([^.]{0,220}(?:arbitrar|violat|unlawful|unconstitutional|invalid|erred|failed|is entitled|are entitled|was entitled|is preempted|are preempted|preempted by)[^.]{0,60})", s, re.I):
            low.append("The district court ruled for the plaintiffs: " + m.group(1) + ".")
    for s in sents:                                  # QI interlocutory appeal: later "denied X's motion, finding..." sentences are the same ruling
        if re.search(r"appeals? (?:from )?the (?:district court['’]s )?(?:denied|denial of) [^.]{0,60}qualified immunity", s, re.I):
            low.append("The district court denied qualified immunity.")
    for s in sents:                                  # "The officers moved for summary judgment, and the court denied their motion. The officers now appeal that denial."
        if re.search(r"\b(?:officers?|defendants?|deputies|troopers?|sheriff|city|county|state)\b[^.]{0,40}\b(?:now )?appeal(?:s|ed)? (?:that|the|this) (?:denial|ruling|order|decision)\b", s, re.I) \
                and re.search(r"moved for (?:summary judgment|judgment on the pleadings|dismissal)[^.]{0,60}(?:and )?the (?:district|trial) court denied (?:their|the|that|his|her|its)\d* motion", " ".join(sents), re.I):
            low.append("The district court denied qualified immunity.")
    for s in sents:                                  # "Defendants-Appellants appeal from an order denying their motion for summary judgment" = the officers lost below
        if re.search(r"appeals? from an? (?:order|decision|ruling)[^;]{0,220}?denying (?:their|the defendants['’]?|defendants['’]?) motion for summary judgment", s, re.I):
            low.append("The district court denied qualified immunity.")
        if re.search(r"\breversed[^.]{0,80}and (?:reinstated?|restored?) the (?:challenged |agency['’]s |final )?(?:rule|regulation|order|policy|permit)", s, re.I):
            low.append("The district court ruled for the plaintiffs: it set aside the rule.")          # the challengers won below and lost on appeal
    for s in sents:                                  # "The court reversed the district court on the denial of qualified immunity ..." = the lower court had denied it
        for m in re.finditer(r"\b(?:reversed|vacated) (?:the (?:district|trial) court )?(?:on|as to|in) the denial of ((?:qualified|official|sovereign|absolute|legislative) immunity)", s, re.I):
            low.append("The district court denied " + m.group(1) + ".")
    for s in sents:                                  # "This is an appeal from the denial of qualified immunity to a city attorney"
        for m in re.finditer(r"\bappeals? from (?:the |a |an )?(?:district court['’]s )?denial of ([^,.;]{3,80})", s, re.I):
            low.append("The district court denied " + m.group(1) + ".")
    for s in app:                                    # "the district court clearly erred in its finding of minority vote dilution" -> plaintiffs won below
        if re.search(r"district court (?:clearly )?erred in (?:its |the )?(?:finding|holding|conclusion|determination)s? (?:of|that) [^.;]{0,80}(?:dilution|discriminat|violat|liab|unlawful|unconstitutional|invalid)", s, re.I):
            low.append("The district court ruled for the plaintiffs.")
    for s in sents:                                  # "On cross-motions for summary judgment, the court entered summary judgment for Eil": the court below (an appellate court enters no judgment)
        if re.search(r"(?:cross-)?motions? for summary judgment,? the court (?:entered|granted) (?:summary )?judgment (?:for|in favor of)", s):
            low.append(re.sub(r"^.*?the court (?=entered|granted)", "The district court ", s))
        if re.search(r"ordered (?:the )?[\w.\- ]{1,30}? to (?:produce|disclose|release)\b[^.]{0,60}(?:records|documents)", s) and re.search(r"\bFOIA|Freedom of Information", text):
            low.append("The district court ruled for the plaintiffs.")
    for s in app:                                    # "affirmed the district court's decision to let Rodriguez's claim proceed"
        if re.search(r"affirmed[^.;]{0,40}(?:decision|ruling|order) to (?:let|allow|permit)[^.;]{0,60}(?:proceed|go forward)", s, re.I):
            low.append("The district court denied the motion to dismiss.")
    for s in app:                                    # "reversed the district court's suppression order" / "vacated the injunction" / "vacated the order granting ..." -> what the lower court did
        if re.search(r"(?:reversed|vacated|vacating|reversing)[^.;]{0,40}(?:suppression order|order suppressing|suppression of)|should not have suppressed", s, re.I):
            low.append("The district court suppressed the evidence.")
        if re.search(r"district court['’]s determination that [^.;]{0,50}(?:established|showed|demonstrated)[^.;]{0,30}likelihood of success", s, re.I):
            low.append("The district court issued an injunction.")
        if re.search(r"(?:reversed|vacated|vacating|reversing)(?![^.;]{0,60}(?:denial|denying|denied|refus))[^.;]{0,60}(?:injunction|order granting (?:a )?(?:preliminary )?injunction|determination that [^.;]{0,40}(?:established|showed|demonstrated)[^.;]{0,30}likelihood of success)", s, re.I):
            low.append("The district court issued an injunction.")
        if re.search(r"(?:reversed|vacated)[^.;]{0,100}(?:remanded )?with instructions to (?:deny|dismiss|reject) (?:the )?(?:habeas )?(?:petition|writ|complaint)\b(?![^.;]{0,40}jurisdiction)", s, re.I) or \
                re.search(r"remanded with instructions to (?:enter judgment (?:for|in favor of)|dismiss)[^.;]{0,50}(?:defendants?|the state|warden|government)", s, re.I):
            low.append("The district court ruled for the plaintiffs.")
    for s in app:                                    # "affirmed the denial of qualified immunity" (no possessive)
        for m in re.finditer(r"(?:affirmed|reversed|vacated)\b[^.;]{0,20}?\bthe denial of ((?:qualified|sovereign|absolute) immunity[^,.;]{0,40})", s, re.I):
            low.append("The district court denied " + m.group(1) + ".")
    for s in app:                                    # "could not reopen the case" -> the lower court reopened it (claimant-side relief)
        if re.search(r"(?:could not|cannot|lacked (?:the )?authority to|erred in|improperly) reopen", s, re.I):
            low.append("The district court reopened the case.")
    for s in app:                                    # "reverse ... and remanded for dismissal of [plaintiff]'s claim" -> the court had refused to dismiss it
        if re.search(r"(?:reverse|reversed|vacated?)\b[^.;]{0,80}remanded? for dismissal of [^.;]{0,50}claims?", s, re.I):
            low.append("The district court denied the motion to dismiss.")
    for s in sents:                                  # "Escondido appeals the district court's ruling that Escondido denied D.O. a FAPE" -> plaintiff won below
        if re.search(r"appeals? the district court['’]s (?:ruling|decision|judgment|order) that [^.]{0,100}(?:denied|violat|liable|failed|breach)", s, re.I):
            low.append("The district court ruled for the plaintiffs.")
    if not re.search(r"\b(?:sentenc|convict|indict|guilty plea|habeas)", text[:3000], re.I):
        for s_ in sents:                             # "the district court issued an order requiring the defendant to ..." -> the plaintiff won below
            if re.search(r"\b(?:district|trial) court (?:issued|entered) an? (?:order|injunction|judgment|decree)[^.;]{0,30}\b(?:requiring|ordering|directing|enjoining|compelling)\b", s_, re.I):
                low.append("The district court ruled for the plaintiffs. [cue]")
        for s_ in sents:                             # an appeal from the DENIAL of the defendants' summary-judgment / immunity motion: the plaintiffs survived
            if re.search(r"\bappeals? from (?:a |the )?(?:district court['’]s )?denial of (?:their|his|her|its|the defendants?['’]?) [^.;]{0,40}\b(?:motions? for summary judgment|qualified immunity)", s_, re.I):
                low.append("The district court denied the defendants' motion for summary judgment. [cue]")
    if re.search(r"\b(?:sentenc|convict|indict|suppress|guilty plea|habeas)", text, re.I) and re.search(
            r"appeal brought by the (?:United States|government)|\b(?:the )?(?:government|United States),?(?: timely)? (?:filed this appeal|appeals\b|appealed\b)|\bappellant,? the (?:United States|government)\b|\b(?:sentencing )?appeal by the (?:United States|government)\b", text, re.I):
        low.append("The district court ruled for the plaintiffs.")          # a prosecution appeal: the defendant won below
    if re.search(r"\bplaintiffs?[\u2010-\u2015-]+ ?appellees?\b", text, re.I) and not re.search(r"\bplaintiffs?[\u2010-\u2015-]+ ?appellants?\b|cross[\u2010-\u2015-]?appeal|interven", text, re.I) \
            and not re.search(r"United States(?: of America)?,? ?plaintiffs?[\u2010-\u2015-]+ ?appellees?|\b(?:sentenc|convict|indict|suppress|guilty plea|habeas|§ ?2255|supervised release)", text, re.I):
        low.append("The district court ruled for the plaintiffs.")          # the party that won below is the appellee: the defendants appealed
    if re.search(r"\bpetitioners?[\u2010-\u2015-]+ ?appellees?\b", text, re.I) and not re.search(r"\bpetitioners?[\u2010-\u2015-]+ ?appellants?\b|cross[\u2010-\u2015-]?appeal|interven", text, re.I):
        low.append("The district court ruled for the plaintiffs.")          # petitioner-appellee: the petitioner won below (e.g. a granted habeas writ the warden appealed)
    if re.search(r"\bdefendants?[\u2010-\u2015-]+ ?appellees?\b", text, re.I) and not re.search(r"\bdefendants?[\u2010-\u2015-]+ ?appellants?\b|cross[\u2010-\u2015-]?appeal", text, re.I) \
            and re.search(r"\b(?:sentenc|convict|indict|suppress|guilty plea)", text, re.I) and not re.search(r"§ ?1983|title vii|42 u\.s\.c|civil rights", text, re.I):
        low.append("The district court ruled for the plaintiffs.")          # a criminal defendant-appellee won below: the government appealed
    for s in sents:
        if re.search(r"\b(?:government|state|city|county|defendants?|officials?|agency|appellants?)\b[^.;]{0,60}\bappeal(?:s|ed)? (?:the )?(?:district courts?['’]?s?\d* |court['’]?s?\d* )?(?:adverse|unfavorable) (?:grants? of )?(?:summary judgment|judgments?|rulings?|orders?)", s, re.I):
            low.append("The district court granted summary judgment in favor of the plaintiffs.")
    for s in app:
        if re.search(r"(?:vacated|reversed)\b[^.;]{0,80}\band remanded[^.;]{0,60}\bto (?:the district court to )?dismiss (?:the )?(?:plaintiffs?['’]s? |their )?[\w ]{0,30}claims?", s, re.I):
            low.append("The district court denied the motion to dismiss.")      # the lower court let the claims go forward; the panel sends them out
    for s in app:
        if re.search(r"(?:reversed|vacated)[^.;]{0,50}?(?:partial |final )?(?:summary )?judgment (?:after[^.;]{0,30}?)?in favor of (?:the )?plaintiffs", s, re.I):
            low.append("The district court granted summary judgment in favor of the plaintiffs.")
    events = []
    ev_list = LOWER_EVENTS
    if issue_id == "arbitration":      # the "claim" is the motion to compel: granting it = claim accepted
        ev_list = [(re.compile(r"(?:granted|granting|grant of)[^.;]{0,50}(?:motion to compel arbitration|compel arbitration)|compelled arbitration|ordered[^.;]{0,40}arbitrat|stayed[^.;]{0,30}pending arbitration", re.I), lambda m: +1),
                   (re.compile(r"denied[^.;]{0,50}(?:motion to compel arbitration|compel arbitration)|refused to compel arbitration", re.I), lambda m: -1)] + LOWER_EVENTS
    for i, s in enumerate(low):
        taken = []
        if issue_id == "arbitration" and any(rx.search(s) for rx, _ in ev_list[:2]):
            ev_list_s = ev_list[:2]
        else:
            ev_list_s = ev_list
        for rx, fn in ev_list_s:
            for m in rx.finditer(s):
                if any(not (m.end() <= a or m.start() >= b) for a, b in taken):
                    continue
                f = fn(m)
                if f is _SKIP:
                    taken.append((m.start(), m.end()))
                elif f is not None:
                    taken.append((m.start(), m.end()))
                    events.append((i, m.start(), f))
    if os.environ.get("CC_DEBUG"):
        print("DEBUG events:", [(low[i][:600], f, [(rx.pattern[:100]) for rx, fn in ev_list if any(fn(m) not in (None, _SKIP) for m in rx.finditer(low[i]))]) for i, _, f in events])
    if events and re.search(r"§ ?22(?:54|55|41)|habeas|post-?conviction", text, re.I):
        conv = lambda i: bool(re.search(r"\b(?:convicted|sentenced|forfeit\w*|restitution)\b", low[i], re.I))
        if any(not conv(i) for i, _, _ in events):
            events = [e for e in events if not conv(e[0])]          # background history ("a state jury convicted him in 2008") is not the habeas court's ruling
    lower = None
    interloc_gov = any(re.search(r"\b(?:officers?|deputy|deputies|sheriff|trooper|detective|officials?|defendants?|state|government|city|county|warden)\b[^.;]{0,60}\b(?:filed|brings?|brought|takes?|took|pursues?) (?:this |an? |their )?(?:timely )?interlocutory appeal|interlocutory appeal (?:by|from) (?:the )?(?:officers?|defendants?|state|government|city)|denied (?:their|the (?:officers|defendants)['’]?) motion[^.;]{0,40}(?:and )?(?:they|defendants|the officers) (?:now )?appeal|interlocutory appeal,? (?:the )?(?:officers?|deputy|defendants?|city|county|state|government)\b[^.;]{0,40}\b(?:challenge|seek|appeal|argue|contend)", s_, re.I) for s_ in sents)
    if interloc_gov:
        lower = +1                      # only an adverse ruling (denied QI / injunction issued) can be appealed interlocutorily
        notes.append("interlocutory appeal by the government/defendant: the adverse ruling below went to the claimant")
    elif events:
        if _PARTY["claim"] or _PARTY["def"]:
            pm = [e for e in events if _names_party(low[e[0]])]
            # a ruling sentence that names a party to THIS case beats one that names nobody (the latter is often another case described in the opinion)
            if pm and len(pm) < len(events) and max(e[0] for e in events) not in {e[0] for e in pm} and not low[max(e[0] for e in events)].endswith("[cue]") and any(re.search(r"judgment|bench trial|verdict", low[e[0]], re.I) for e in pm):
                events = pm
        events.sort()
        last_sent = events[-1][0]
        fates_last = {f for i, _, f in events if i == last_sent}
        # a sentence that both granted and denied relief ("granted QI as to one, denied it as to three") is a split ruling
        lower = events[-1][2] if len(fates_last) == 1 else None
        if lower is None:
            notes.append("lower court ruling was split")
            if any(GOV_APPEALED.search(s_) for s_ in sents):            # the party that lost something below is the one appealing
                lower = +1
                notes.append("split ruling: the government/defendant appeals, so the claimant won the part at issue")
            elif any(CLAIMANT_APPEALED.search(s_) for s_ in sents):
                lower = -1
    else:
        if any(GOV_APPEALED.search(s) for s in sents):
            lower = +1
        elif any(CLAIMANT_APPEALED.search(s) for s in sents):
            lower = -1
    if lower is None:
        lower = (_appellant_by_argument(sents) * (-1 if issue_id in ("criminal", "death_penalty") else 1)) or None   # in a criminal case the claimant is the defendant
    # the appeals court often restates who won below: "affirmed the judgment in favor of the school district"
    if lower is None and not events:
        for s_ in app:
            m = re.search(r"(?:judgment|decision|ruling|order|dismissal|summary judgment)[^.;]{0,25}?\b(?:in favor of|for)\s+(?:the\s+)?(?P<b>[\w'’-]+)", s_, re.I)
            if m:
                lower = +1 if re.fullmatch(CLAIMANT_WORD, m.group("b"), re.I) else -1
                break
    roles_m = re.search(r"Caption roles: ([^\n]*?(?:Appellants?|Appellees?)\.)", text)
    if roles_m:                                       # the caption names the appellee, who is the party that won below (set by analyze_opinions.caption_roles)
        rl = roles_m.group(1).lower()
        pa = re.search(r"\b(?:plaintiffs?|petitioners?)-appellants?\b", rl)
        pe = re.search(r"\b(?:plaintiffs?|petitioners?)-appellees?\b", rl)
        dn = re.search(r"cross|intervenor|third|counter", rl)
        crim = re.search(r"\b(?:sentenc|convict|indict|suppress|guilty plea|supervised release|§ ?2255)", text, re.I)
        pl_a = re.search(r"\bplaintiffs?-appellants?\b", rl)
        pl_e = re.search(r"\bplaintiffs?-appellees?\b", rl)
        df_a = re.search(r"\bdefendants?-appellants?\b", rl)
        df_e = re.search(r"\bdefendants?-appellees?\b", rl)
        k1_, k2_ = _PARTY.get("kind1"), _PARTY.get("kind2")
        first_is_gov = bool(_PARTY.get("first_gov"))
        if not first_is_gov and re.search(r"\b(?:was|were) convicted\b|\bpleaded guilty|\bpled guilty|\bguilty plea\b|\bsupervised release\b|\bjury (?:found|convicted)[^.]{0,60}\bguilty\b", text[:700], re.I) and not re.search(r"\bfederal tort claims|\bsection 1983|§ ?1983", text[:3000], re.I) and re.search(r"\bconvicted\b|\bpleaded guilty|\bpled guilty|\bguilty plea\b|\bsupervised release\b", text[:700], re.I):
            first_is_gov = True                                         # a caption without party names: a plaintiff-appellee in a criminal case is the government
        if first_is_gov and _PARTY.get("second_gov") and not re.search(r"\bconvicted\b|\bindict|\bpleaded guilty|\bsentenc", text[:3000], re.I):
            first_is_gov = False                                        # "United States v. State of X": a civil suit, the plaintiff is the claimant
        roles_lower = None
        if _ROLE_RULES and not dn and not (pe and pa):
            if re.search(r"\bpetitioners?-appellees?\b", rl) and not re.search(r"\bpetitioners?-appellants?\b", rl):
                roles_lower = +1                                    # petitioner-appellee: the writ / petition had been granted
            elif not pl_a and pl_e and df_a and not df_e or (pl_e and df_a and not pl_a):
                if first_is_gov:
                    roles_lower = -1                                # "United States v. X", X appealing: the conviction / denial stood
                elif k1_ in ("business", "agency") and k2_ not in ("business", "agency"):
                    roles_lower = -1                                # a company or agency won below against an individual: the claimant (the individual) lost
                else:
                    roles_lower = +1
            elif pl_a and df_e and not pl_e and not df_a:
                if first_is_gov:
                    roles_lower = +1                                # the government appeals: the defendant won below
                elif k1_ in ("business", "agency") and k2_ not in ("business", "agency"):
                    roles_lower = +1                                # the company / agency lost below to an individual claimant
                else:
                    roles_lower = -1
        if roles_lower is not None:
            lower = roles_lower
            notes.append("caption roles: the appellee won below")
    lower_known = lower is not None

    struct, strength, disp = None, 0, "unknown"
    petitioner_is_claimant = not (issue_id == "labor" and re.search(r"nlrb|labor relations board|\benforce", text, re.I))
    if _PARTY.get("pet_claimant") is not None:
        petitioner_is_claimant = _PARTY["pet_claimant"]      # the caption told us who the petitioner is (a union petitioning the NLRB is the claimant; an employer is not)
    if lower_known and re.search(r"writ of mandamus|petitions? (?:us )?for (?:a )?(?:writ of )?mandamus", text, re.I):
        petitioner_is_claimant = lower < 0     # mandamus is sought by whoever lost the order below: a defendant who lost certification is not the claimant
    if pet_g or pet_d:
        pf = +1 if pet_g else -1
        struct = pf if petitioner_is_claimant else -pf
        strength = 2
        disp = "petition_granted" if pet_g else "petition_denied"
        notes.append(f"petition {'granted' if pet_g else 'denied'}")
    elif re.search(r"\bgranted (?:the |a |an |its |their )?(?:emergency )?(?:motion for (?:a )?)?stay\b", app_text, re.I) and not (aff or rev):
        mov_gov = bool(re.search(r"(?:government|state|united states|city|county|appellants?|defendants?|agency|secretary|officials?|tennessee|texas|florida|ohio|kentucky|michigan)\b[^.]{0,80}\b(?:moved|motion|asked|sought|requested)[^.]{0,40}stay|likely to succeed on (?:its|their) appeal", app_text + " " + text, re.I))
        struct, strength, disp = (-1 if mov_gov else +1), 2, "stay_granted"
        notes.append("panel granted a stay pending appeal sought by the " + ("government/defendant: claim lost" if mov_gov else "claimant"))
    elif mm and not (aff or rev):
        gov_movant = bool(re.search(r"(?:government|state|united states|city|county|appellants?|defendants?|agency|secretary|officials?)['’]?s?\b[^.]{0,80}\b(?:stay|injunction|motion)|(?:stay|injunction|motion)[^.]{0,80}\b(?:government|appellants?|defendants?)\b|harms the government", app_text + " " + text, re.I)) and not re.search(r"(?:plaintiffs?|petitioners?)['’]s? (?:emergency )?motion", app_text, re.I)
        struct, strength, disp = (+1 if gov_movant else -1), 2, "motion_denied"
        notes.append("panel denied the " + ("government/defendant's" if gov_movant else "claimant's") + " emergency motion")
    elif aff or rev or rem:
        disp = "affirm" if aff else "reverse"
        lf = lower if lower_known else -1  # default: the appellant lost below
        struct = lf if aff else -lf
        strength = 2 if lower_known else 1
        if not lower_known:
            notes.append("lower-court result not stated; assumed the claim lost below")
        else:
            notes.append(f"claim {'accepted' if lf > 0 else 'rejected'} below, {disp}ed" if aff else
                         f"claim {'accepted' if lf > 0 else 'rejected'} below, reversed")
        if rem and not aff and not rev:
            strength = 1
            notes.append("remand only")

    # --- holding language
    hold = 0.0
    for s in app:
        if re.match(r"\s*(?:The )?(?:district|trial) court\b", s) and re.search(r"\b(?:entered|granted) (?:summary )?judgment|\bruled|\bheld|\bfound", s):
            s = re.split(r",? (?:holding|reasoning|concluding|finding|determining)\b", s)[0]      # what the court below held is not this court's holding
        s2 = re.sub(r"\((?:[^()]*[“”\"][^()]*)\)", " ", _ARGUING.sub(" ", s))      # a parenthetical quoting another court's holding is not this court's
        s2 = re.sub(r"(?:was |is )?(?:either )?[“\"]?contrary to,? or (?:involved )?an unreasonable application of,? clearly established(?: federal law)?[”\"]?|[“\"]?based on an unreasonable determination of the facts[”\"]?", " ", s2, flags=re.I)      # the AEDPA standard quoted, not a holding
        s2 = re.sub(r"\b(?:not|no|never|neither|fail(?:ed|s)? to)\b[^.;]{0,70}?clearly established", " CLEARLYUNEST ", s2, flags=re.I)      # "has not shown any clearly established law": the claim fails
        s2 = re.sub(r"reasonably applied clearly established|(?:not|neither|nor) contrary to,? or an unreasonable application of,? clearly established", " ", s2, flags=re.I)
        s2 = re.sub(r"\brejected (?:this|that|his|her|their|the|plaintiffs?['’]s?|[\w.\-]+['’]s) (?:final |remaining |alternative )?(?:argument|contention)s?\b", " ", s2, flags=re.I)
        s2 = re.sub(r"\brejected the (?:first|second|third|former|latter) (?:claim|argument|contention)s?,? but (?:agreed|accepted|sided)[^.]{0,40}", " ", s2, flags=re.I)      # a split ruling, decided by the disposition that follows
        s2 = re.sub(r"\brejected (?:the |its |their )?(?:state|government|commonwealth|respondents?|warden|secretary|agency|city|county|defendants?|employer|school district|board)['’]?s?['’]? (?:argument|contention|position)s?\b", "REJECTEDGOVARG", s2, flags=re.I)
        for rx, pol, w, neg in HOLDING:
            for m in rx.finditer(s2):
                p = -pol if (neg and _negated(s2, m.start())) else pol
                if not petitioner_is_claimant and "enforce" not in rx.pattern:
                    p = -p                    # NLRB enforcement: the Board is the "claimant", so employer-side findings read the other way
                if rx.pattern.startswith("(?<!un)likely") and re.search(r"\b(?:state|government|appellants?|defendants?|officials?|city|county|agency|" + _STATE_NAMES + r")\b[^.]{0,40}$", s2[max(0, m.start() - 60):m.start()], re.I):
                    p = -p                    # "Tennessee is likely to succeed on appeal": the government, not the claimant
                hold += p * w
                notes.append(f"holding: '{m.group(0)[:40]}' -> {'claim wins' if p > 0 else 'claim loses'}")
                break
    hold = max(-3.0, min(3.0, hold))

    if struct is None and hold == 0:
        return FateResult(None, 0.0, disp, "unknown", notes + ["no disposition or holding language found"])
    score = (struct or 0) * strength + hold
    if score == 0:
        return FateResult(None, 0.0, disp, "unknown", notes + ["signals cancel out"])
    fate = score > 0
    if struct is not None:
        conf = 0.8 if strength == 2 else 0.6
        if hold * struct < 0:
            conf -= 0.25 * min(abs(hold), 2)
        elif hold * struct > 0:
            conf += 0.1
    else:
        conf = 0.45 + 0.1 * min(abs(hold), 3)
    return FateResult(fate, max(0.05, min(conf, 0.95)), disp,
                      "unknown" if lower is None else ("accepted" if lower > 0 else "rejected"), notes)


# --------------------------------------------------------------------------------------
# Step 1: issue
# --------------------------------------------------------------------------------------
_CRIM_MARK = re.compile(r"\b(?:convicted|convictions?|kidnapping|pleaded guilty|pled guilty|sentenced|sentencing|indictment|supervised release|"
                        r"guidelines?|armed career criminal|suppress\w*)\b", re.I)
_GUN_CLAIM = re.compile(r"second amendment|\bbruen\b|\bheller\b|concealed[- ]carry|carry (?:license|permit)|(?:gun|firearms?|weapons?|magazines?) (?:ban|ordinance|regulation|law|restriction|licens)|"
                        r"ban on (?:guns|firearms|magazines|assault)|(?:license|permit) to (?:carry|purchase)|ghost gun|machine ?gun ban", re.I)


def score_issues(text: str) -> list[tuple[str, float]]:
    out = []
    for iid, iss in ISSUES.items():
        raw = sum(w for rx, w in iss.patterns if rx.search(text))
        if iid == "police" and raw and re.search(r"qualified immunity", text, re.I) and len(re.findall(r"\b(?:officers?|police|deputy|deputies|trooper|sheriff|detective)\b", text, re.I)) >= 3:
            raw += 3         # a qualified-immunity appeal by law enforcement is a police-misconduct case whatever the underlying right (speech, search, ...)
        if iid == "covid" and raw and ((len(re.findall(r"covid|coronavirus|pandemic", text, re.I)) < 2 and not re.search(r"stay[- ]at[- ]home|lockdown|public[- ]health order|mask(?:ing)? (?:mandate|requirement)|vaccin\w+ (?:mandate|requirement)|shelter[- ]in[- ]place|capacity limits?", text, re.I)) or re.search(
                r"rearraign|arraignment|pretrial release|release condition|housing (?:condition|requirement)|supervised release|deliberate indifference|bureau of prisons|\bBOP\b|\bprisoners?\b|\binmates?\b|incarcerat|\bhabeas\b|sentenc|\bconvict|indict|compassionate release|absentee|\bballots?\b|\bvoters?\b|\bsnap\b|food stamps|supplemental nutrition|unemployment (?:benefits|insurance)|medicaid|social security", text, re.I)):
            raw = 0          # a passing mention, or a prison / criminal case where COVID is only the backdrop: the decisive subject is criminal / prison
        if iid == "guns" and raw and _CRIM_MARK.search(text) and not _GUN_CLAIM.search(text):
            raw *= 0.35      # a prosecution that merely involves a firearm (felon-in-possession, sentencing) is a criminal appeal
        if raw:
            out.append((iid, raw))
    return sorted(out, key=lambda x: -x[1] * (1 + ISSUES[x[0]].priority / 20))


def pick_issue(text: str):
    ranked = [r for r in score_issues(text) if r[1] >= MIN_ISSUE_SCORE]
    if not ranked:
        return None, None, 0.0, ranked
    top_id, top = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = (top - second) / top
    conf = min(1.0, top / 7.0) * (0.6 + 0.4 * margin)
    sec = ranked[1][0] if len(ranked) > 1 else None
    return top_id, sec, conf, ranked


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------
@dataclass
class Coding:
    issue: str                      # issue id, "neutral:<id>" for known non-ideological areas, or "unclassified"
    secondary_issue: Optional[str]
    direction: int                  # +1 liberal outcome, -1 conservative outcome, 0 neither / unknown
    confidence: float               # 0..1
    weight: float                   # issue weight x procedural discount (use with confidence when aggregating)
    claim_succeeded: Optional[bool]
    disposition: str
    needs_review: bool
    reason: str                     # short human-readable explanation
    backend: str = "rules"

    def as_dict(self):
        return asdict(self)


_OTHER_DISPOSITION = re.compile(r"[^.]*\b(?:concurrently filed|separate) (?:memorandum|disposition)[^.]*\.|[^.]*\bin a memorandum disposition[^.]*\.", re.I)


_PAGE_HEADER = re.compile(r"United States Court of Appeals(?: for the)? (?:Fifth|Sixth|Ninth|[A-Z][a-z]+) Circuit\s+(?:F\s?I\s?L\s?E\s?D\s+[A-Z][a-z]+ \d{1,2}, \d{4}\s+)?(?:Lyle W\. Cayce\s+Clerk\s+)?"
                          r"(?:Case: [\d-]+\s+Document: \d+\s+Page: \d+\s+Date Filed: [\d/]+\s+)?(?:No\. [\d-]+(?: c/w [\d-]+)?\s+\d{0,3}\s*)?"
                          r"|\bNo\. \d{2}-\d{4,5}\s+\d{1,3}\b")


_PAST = {"affirm": "affirmed", "reverse": "reversed", "vacate": "vacated", "remand": "remanded", "dismiss": "dismissed", "deny": "denied",
         "grant": "granted", "enforce": "enforced", "uphold": "upheld", "reject": "rejected", "decline": "declined", "hold": "held",
         "conclude": "concluded", "enter": "entered", "render": "rendered", "set": "set"}
_PAST_ALT = "|".join(_PAST)
_WILL_ACT = re.compile(rf"(?:\b(?:the court|we|this court|I)|^\s*\d{{0,3}})\s*will\s+(?:also |therefore |thus |accordingly |hereby |likewise )?({_PAST_ALT})\b", re.I)
_WILL_PASS = re.compile(rf"(?:^|[,;:]\s+)((?:the|this|that|his|her|their|its)\b[^,;:.]{{0,140}}?)\s+will\s+(?:also\s+)?be\s+({_PAST_ALT[:-4]}ed|affirmed|reversed|vacated|remanded|dismissed|denied|granted|enforced|upheld)\b", re.I)
_COMPOUND_FUT = re.compile(rf"\b(and|but|,)\s+(?:will\s+)?({_PAST_ALT})\b(?!ed|ing)", re.I)


# a rehearing opinion recites "vacated the court's earlier opinion" -- that is housekeeping, not this opinion's ruling
_STATE_NAMES = "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming"
# the summariser sometimes garbles a declined remand into "The court remanded for an evidentiary hearing ... and find that such a hearing is not warranted"
_GARBLED_REMAND = re.compile(r"[^.]{0,40}\bremanded for an? [\w ]{0,30}hearing\b[^.]{0,120}\b(?:is|are) not warranted\.?", re.I)
_GARBLED_ARGUES = re.compile(r"\bThe court (?:reversed|vacated|affirmed) (?=(?:finally|first|second|third|next|lastly|moreover|however|also|further),? [A-Z][\w.\-]* (?:argues|contends|asserts|claims|maintains))", re.I)   # "we reverse. Finally, X argues..." with the period lost
_GARBLED_CAPS = re.compile(r"\b(denied|granted|dismissed)\s+cONCLUSION\b[^.]{0,120}?\bthe (petitions?)( for review)?", re.I)                               # "The court denied CONCLUSION For these reasons, the petitions for review."
_GARBLED_VACATED = re.compile(r"\bThe court (?:vacated|reversed) based on [^.]*\.", re.I)
# narration of an EARLIER appeal in the same case ("the defendant immediately appealed; the court affirmed in part and dismissed in part")
_PRIOR_APPEAL_NARR = re.compile(r"[^.]*\b(?:immediately|then|later|promptly|timely) appealed[,;]\s*(?:and\s+)?the (?:court|panel)\s+(?:affirmed|reversed|vacated)[^.]*\.", re.I)
_REHEARING_VACATUR = re.compile(r"[^.]{0,120}\b(?:vacated|vacate|withdr[ae]w)\b[^.]{0,30}\b(?:earlier|prior|previous|original|panel)(?: opinion| decision)[^.]*\.", re.I)
# standard-of-review boilerplate: "we reverse findings of fact only when the record compels a reversal"
_STD_OF_REVIEW = re.compile(r"[^.]{0,60}\b(?:reverse|reversed|reverses)\b[^.]{0,30}\bfindings? of fact\b[^.]{0,30}\bonly when\b[^.]*\.", re.I)
# immigration: "dismissed in part and denied in part [the] petition for review" = the petitioner lost
_PFR_PART = re.compile(r"\b(?:dismissed|dismiss|denied|deny) in part and (?:dismissed|dismiss|denied|deny) in part (?:\w+['’]s |the )?petition(?: for review)?", re.I)


def normalize_future(text: str) -> str:
    """'we will affirm' / 'the petition will be denied' / 'will vacate ... and remand' -> past tense ('The court affirmed ...').
    The 3rd Circuit announces every disposition in the future tense."""
    out = []
    for sent in split_sentences(text):
        if re.search(r"\bwill\b", sent, re.I):
            m = _WILL_PASS.search(sent)
            if m and not re.search(r"^(?:the|this|that|his|her|their|its)\s+(?:court|panel)\b", m.group(1), re.I):
                v = m.group(2).lower()
                sent = sent[:m.start()] + (sent[m.start():m.start(1)]) + f"The court {v} " + m.group(1)[0].lower() + m.group(1)[1:] + sent[m.end():]
            m = _WILL_ACT.search(sent)
            if m:
                head = sent[:m.start()] + "The court " + _PAST[m.group(1).lower()]
                tail = sent[m.end():]
                tail = _COMPOUND_FUT.sub(lambda c: c.group(1) + " " + _PAST[c.group(2).lower()], tail)
                sent = head + tail
        out.append(sent)
    return " ".join(out)


def _unicode_clean(t: str) -> str:
    """7th Circuit PDFs carry ligatures (aﬃrmed, ﬁnd) and non-breaking hyphens (Plaintiff\u2011Appellee): fold both so the regexes see plain text."""
    import unicodedata
    t = unicodedata.normalize("NFKC", t)
    t = re.sub("[\u2010-\u2015\u2212]", "-", t)
    return re.sub(r"(?<=[a-z])- (?=[A-Z][a-z])", "-", t)          # line-break hyphen left a space: "Jani- King" -> "Jani-King"


_KIND_RULES = True
_ROLE_RULES = True


_VOLUNTARY_DISMISSAL = re.compile(
    r"\b(?:appellants?|plaintiffs?|petitioners?|defendants?|parties|counsel)\b[^.]{0,80}?\b(?:asked|moved|requested|sought|stipulat\w+|filed (?:a |an )?(?:unopposed |joint )?(?:motion|stipulation))[^.]{0,60}?"
    r"\b(?:to )?(?:voluntarily )?dismiss(?:al of)? (?:the|their|these|this|all)\s+(?:\w+\s+){0,2}appeals?\b"
    r"|\bvoluntar(?:y|ily) dismiss(?:al|ed)?\b[^.]{0,20}?\b(?:of )?(?:the|their|this) appeals?\b|\bRule 42\(b\)", re.I)


def classify_case(summary: str, title: str = "", contested: bool = False) -> Coding:
    """`contested` = a judge dissented (in whole or part).  Then an 'affirmed in part, reversed in part' ruling is not left uncoded: it is
    coded by the part reversed (see analyze_fate)."""
    set_parties(title)
    text = _unicode_clean(summary or "")
    text = re.sub(r"\bnon-?resident aliens?\b|\balienage\b|\bcitizens? (?:or subjects? )?of a foreign state\b", " ", text, flags=re.I)      # diversity jurisdiction, not immigration
    text = re.sub(r"The court agreed with the district court['’]s (?:dismissal|judgment|grant of summary judgment|rulings?) (?:of|on) all (?:of )?(?:the )?[\w ]{0,30}?claims except (?:for )?(?:the dismissal of )?", "The court affirmed in part and reversed in part as to ", text)
    text = re.sub(r"The court (?:reversed|vacated) [“\"‘']?only (?:if|when|where)[^.]*\.?", " ", text)      # a quoted standard of review, not a disposition
    text = _PAGE_HEADER.sub(" ", text)
    text = _REHEARING_VACATUR.sub(" ", text)
    text = _STD_OF_REVIEW.sub(" ", text)
    text = _GARBLED_REMAND.sub(" ", text)
    text = _GARBLED_VACATED.sub(" ", text)
    text = _GARBLED_ARGUES.sub("", text)
    text = _GARBLED_CAPS.sub(lambda m: f"The court {m.group(1).lower()} the {m.group(2)}{m.group(3) or ''}", text)
    if re.search(r"\b(?:dismissed|dismiss) the appeal\b", text, re.I):
        text = _PRIOR_APPEAL_NARR.sub(" ", text)
    text = _PFR_PART.sub("denied the petition for review", text)
    text = normalize_future(text)
    text = _OTHER_DISPOSITION.sub(" ", text)     # issues decided in a different (concurrent) disposition are not this opinion's issue
    if not text.strip():
        return Coding("unclassified", None, 0, 0.0, 0.0, None, "unknown", True, "empty summary")

    if _VOLUNTARY_DISMISSAL.search(text):         # the appellants themselves gave up the appeal (Rule 42(b)): nobody won or lost on the merits
        return Coding("neutral:voluntary_dismissal", None, 0, 0.0, 0.0, None, "dismiss", False, "appeal dismissed on the appellants' own motion: no liberal/conservative outcome")

    issue_id, secondary, issue_conf, _ = pick_issue(f"{title}. {text}" if title else text)

    if issue_id is None:
        return Coding("unclassified", None, 0, 0.0, 0.0, None, "unknown", False, "no issue matched; treated as not ideological")
    if issue_id == "arbitration" and secondary in ("trademark_copyright", "patent", "commercial", "maritime", "tax", "securities_antitrust"):
        issue_id = f"{secondary}"            # a business-to-business arbitration award (trademark, patent...) is not an employee/consumer arbitration fight
    k1_, k2_ = (_PARTY.get("kind1"), _PARTY.get("kind2")) if _KIND_RULES else (None, None)
    _tp = re.split(r"\s+v\.?s?\.?\s+", title or "", maxsplit=1, flags=re.I)
    _both_ins = len(_tp) == 2 and all(re.search(r"\b(?:insurance|insurer|indemnity|casualty|assurance|underwriters)\b", x, re.I) for x in _tp)      # insurer against insurer: no policyholder to side with
    if _both_ins and issue_id in ("consumer_tort", "benefits", "property", "arbitration", "regulation", "tax", "labor", "environment"):
        return Coding("neutral:business_dispute", secondary, 0, issue_conf, 0.0, None, "unknown", False, "insurer against insurer: no liberal/conservative side")
    if k1_ == "business" and k2_ == "business" and issue_id in ("consumer_tort", "benefits", "property", "arbitration", "regulation", "tax", "labor", "environment") \
            and not re.search(r"\b(?:insurance|insurer|indemnity|casualty|assurance|underwriters|bank|mortgage|credit|lending)\b", title or "", re.I) \
            and not re.search(r"class action|putative class|lead plaintiff|multidistrict|\binsurer\b|duty to defend|insurance polic", text, re.I):
        return Coding("neutral:business_dispute", secondary, 0, issue_conf, 0.0, None, "unknown", False, "business against business: no liberal/conservative side")
    if k1_ == "business" and k2_ == "agency" and issue_id in ("consumer_tort", "voting", "criminal", "property", "tax"):
        issue_id = "regulation"              # a company challenging a government agency is a regulatory challenge whatever the statute's subject
    if issue_id == "regulation" and k1_ is None and k2_ == "business" and not _PARTY.get("first_gov"):
        issue_id = "consumer_tort"           # an individual suing a company is not a company challenging a regulator
    if issue_id in NEUTRAL_IDS:
        return Coding(f"neutral:{issue_id}", secondary, 0, issue_conf, 0.0, None, "unknown", False,
                      f"non-ideological area ({issue_id})")

    if issue_id == "speech" and re.search(r"lanham act|likelihood of confusion|trademark infring|squirtco", text, re.I):
        return Coding("neutral:trademark_copyright", secondary, 0, issue_conf, 0.0, None, "unknown", False, "non-ideological area (trademark; a First Amendment point is incidental)")
    iss = ISSUES[issue_id]
    direction = iss.direction
    note = ""
    ov_text = _CITATION.sub(" ", text)      # parties named only inside citations ("Sierra Club v. FERC") are not parties here
    for rx, d in iss.overrides:
        if rx.search(ov_text):
            direction, note = d, f" (claimant-side override -> {d:+d})"
            break
    if issue_id in ("lgbtq", "discrimination", "race", "civil_rights") and re.search(r"hate crimes? (?:prevention )?act|18 U\.S\.C\. § ?249", text, re.I):
        direction, note = -1, " (hate-crime prosecution: the defendant is the claimant -> -1)"
    if issue_id == "lgbtq" and re.search(r"\bpreach|sincerely held religious|religious (?:objection|belief|beliefs)", text, re.I) and re.search(r"first amendment|free exercise|free speech|title vii", text, re.I):
        direction, note = -1, " (religious objector/preacher as claimant on an LGBTQ-related dispute -> -1)"
    if issue_id in ("speech", "discrimination") and re.search(r"speech first|alliance defending freedom|turning point|young americans for|students for fair admissions|liberty counsel|christian legal society", title or "", re.I):
        direction, note = -1, " (conservative advocacy organisation as claimant -> -1)"
    if issue_id in ("benefits", "property", "housing") and re.search(r"(?:corporate )?landlords?\b[^.]{0,200}(?:contracts clause|takings|guarant|eviction|rent)|plaintiffs[^.]{0,80}landlords", text, re.I) and re.search(r"contracts clause|takings clause", text, re.I):
        direction, note = -1, " (landlords challenging tenant-protection laws -> -1)"
    _PARTY["pet_claimant"] = None
    kp = _kind_pole(issue_id, text)
    if kp:
        direction, note = kp
        _PARTY["pet_claimant"] = True
    if issue_id == "voting" and direction == -1 and note and re.search(r"democrat|\bdnc\b|dscc|dccc|naacp|league of women voters|aclu|urban league|common cause|brennan|campaign legal", title or "", re.I):
        direction, note = iss.direction, ""        # a Republican organisation named in the text was an intervenor, not the claimant
    if issue_id == "voting" and re.search(r"(?:Speaker|President Pro Tempore|legislative leaders?|General Assembly|Senate Leader)[^.]{0,250}\bintervene|\bintervene[^.]{0,250}(?:Speaker|President Pro Tempore|legislative leaders?|General Assembly)", text, re.I):
        direction, note = -1, " (legislators seeking to intervene to defend a statute: claimant = defence side -> -1)"
    if not kp and (issue_id in ("environment", "regulation") or (issue_id == "labor" and not re.search(r"nlrb|labor relations board|\benforce", text, re.I))) and _corporate_claimant_vs_government(title) and not re.search(r"motion to intervene[\s\S]{0,400}(?:conservation|environmental)|(?:conservation|environmental)[^.]{0,80}groups?[^.]{0,200}(?:intervene|intervention)", text, re.I):
        direction, note = -1, " (corporate claimant v. government -> -1)"

    if issue_id == "covid" and re.search(r"prohib[\w\- ]{0,8}? (?:all )?(?:businesses|employers|entities)[^.]{0,80}(?:requir\w+|demand\w*)[^.]{0,60}(?:proof|documentation|certif\w+)[^.]{0,40}(?:vaccin|covid)|vaccin\w+ (?:passport|documentation|proof)[^.]{0,80}(?:ban|prohibit|statute)", text, re.I):
        direction, note = +1, " (challenge to a ban on vaccine-proof requirements: challenger = liberal pole)"
    if issue_id == "labor" and re.search(r"\bthe unions?['’]s? (?:conduct|actions|campaign)|(?:unions?|workers?)[^.]{0,40}(?:defendants?|appellees?)\b[^.]{0,200}(?:hobbs act|rico|tortious interference)|(?:hobbs act|rico)[^.]{0,120}\bunions?\b", text, re.I):
        direction, note = -1, " (employer suing a union -> -1)"
    fate = analyze_fate(text, issue_id, mixed_as_reversal=contested)
    procedural = bool(PROCEDURAL.search(text))
    weight = iss.weight * (0.5 if procedural else 1.0)
    reason = f"{iss.label}{note}; " + "; ".join(fate.notes[:4])

    if direction == 0:
        return Coding(issue_id, secondary, 0, issue_conf, weight, fate.claim_succeeded, fate.disposition, False,
                      reason + "; no ideological pole identified for this speech case")
    if fate.claim_succeeded is None:
        return Coding(issue_id, secondary, 0, 0.0, weight, None, fate.disposition,
                      fate.disposition != "mixed", reason)

    final = direction if fate.claim_succeeded else -direction
    conf = round(issue_conf * fate.confidence, 3)
    return Coding(issue_id, secondary, final, conf, weight, fate.claim_succeeded, fate.disposition,
                  conf < 0.4, reason)


_CITATION = re.compile(r"\b[A-Z][\w'’.&-]*(?: (?:[A-Z][\w'’.&-]*|of|the|for|and|&)){0,5} v\. [A-Z][^,;()]{0,40}")
_GOV_WORDS = re.compile(r"\b(?:united states|secretary|director|administrator|commissioner|department|agency|bureau|service|epa|interior|forest|corps|board|president|attorney general|governor|state of|city of|county)\b", re.I)
_CORP = re.compile(r"\b(?:inc|llc|l\.l\.c|corp|corporation|company|co|ltd|lp|association|industries|timber|energy|oil|gas|mining|coal)\b\.?", re.I)


def _corporate_claimant_vs_government(title: str) -> bool:
    parts = re.split(r"\s+v\.?s?\.?\s+", title or "", maxsplit=1, flags=re.I)
    return len(parts) == 2 and bool(_CORP.search(parts[0])) and not re.search(r"non-?profit|not-for-profit", parts[0], re.I) and bool(_GOV_WORDS.search(parts[1])) and not _GOV_WORDS.search(parts[0])


def vote_direction(majority_direction: int, role: str) -> int:
    """Per-judge direction. Dissenters vote opposite to the majority outcome; partial dissents are 0."""
    if role == "majority":
        return majority_direction
    if role == "dissent":
        return -majority_direction
    return 0


if __name__ == "__main__":
    import sys
    c = classify_case(" ".join(sys.argv[1:]))
    print(c)

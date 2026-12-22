"""Deterministic, multilingual understanding of customer messages.

Handles English, Hindi (Devanagari), Hinglish (Roman Hindi) and Tamil. It is the first
line of understanding: fast, free, auditable. Anything it is not sure about is marked
``confident=False`` so the orchestrator can ask the LLM (when configured) or ask the
customer to clarify.

Note on matching: Devanagari and Tamil vowel signs are combining marks, which Python's
``\\w`` does not treat as word characters, so Indic phrases are matched as substrings
and Latin phrases with word boundaries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from app.conversation import dates
from app.conversation.lang import detect as detect_lang

# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------

INTENTS = (
    "opt_out",          # STOP / unsubscribe
    "abusive",          # abuse or "stop bothering me" with nothing actionable
    "no_promise",       # asks for discount / refund / freebies
    "refuse",           # doesn't want it / never ordered -> RTO
    "prepaid",          # wants to pay online
    "address",          # gives address details
    "reschedule",       # gives a day and/or slot
    "wants_delivery",   # wants it, no time given yet
    "affirm",           # yes / correct
    "deny",             # no / wrong
    "question",         # who is this / what is this about
    "off_topic",        # cricket scores, phone recommendations ...
    "unclear",
)


@dataclass
class Parse:
    intent: str = "unclear"
    confident: bool = False
    day_offset: int | None = None
    date: date | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None          # as typed (may be invalid, e.g. 5 digits)
    no_landmark: bool = False           # customer says there is no landmark
    refusal_reason: str | None = None   # not_ordered | no_longer_wanted
    abusive: bool = False
    lang: str | None = None
    source: str = "rules"
    notes: list[str] = field(default_factory=list)

    @property
    def has_time(self) -> bool:
        return self.day_offset is not None or self.date is not None or self.slot is not None

    @property
    def has_address(self) -> bool:
        return bool(self.line1 or self.landmark or self.pincode)


# ---------------------------------------------------------------------------
# Matching helpers
# ---------------------------------------------------------------------------

INDIC_RE = re.compile(r"[\u0900-\u097F\u0B80-\u0BFF]")
TAMIL_CHAR = re.compile(r"[\u0B80-\u0BFF]")
DEVA_CHAR = re.compile(r"[\u0900-\u097F]")
# Devanagari letters and signs, without the danda punctuation (U+0964/0965).
_DEVA_CLASS = r"\u0900-\u0963\u0966-\u097F"
_PAT_CACHE: dict[str, re.Pattern] = {}


def _compile(p: str) -> re.Pattern:
    """Script-aware matcher.

    * Latin: word boundaries (so "kal" doesn't fire inside "kalyan").
    * Devanagari: boundaries on Devanagari letters (so "जी" doesn't fire inside "जीता").
    * Tamil: substring on stems, because Tamil glues suffixes onto words (நாளைக்கு, ஆன்லைனில்).
    """
    c = _PAT_CACHE.get(p)
    if c is None:
        if TAMIL_CHAR.search(p):
            c = re.compile(re.escape(p))
        elif DEVA_CHAR.search(p):
            c = re.compile(r"(?<![" + _DEVA_CLASS + r"])" + re.escape(p) + r"(?![" + _DEVA_CLASS + r"])")
        else:
            c = re.compile(r"(?<![a-z0-9])(?:" + p + r")(?![a-z0-9])")
        _PAT_CACHE[p] = c
    return c


def _has(text_low: str, phrases: list[str]) -> bool:
    return any(_compile(p).search(text_low) for p in phrases)


def _norm(text: str) -> str:
    t = text.lower()
    t = t.replace("’", "'").replace("‘", "'")
    t = re.sub(r"\s+", " ", t)
    return t.strip()


# ---------------------------------------------------------------------------
# Lexicons
# ---------------------------------------------------------------------------

OPT_OUT = [
    r"unsubscribe", r"opt[- ]?out", r"stop (?:all )?(?:messag\w*|sending|texting|whatsapp\w*|contacting|msg\w*|spamming)",
    r"(?:don'?t|do not|dont) (?:message|text|contact|msg|whatsapp) me", r"no more (?:messages|msgs|texts)",
    r"bhejna band", r"bhejna bandh", r"message (?:mat|band|bandh|na) (?:karo|bhejo|bhejna|kijiye)", r"msg mat",
    r"mat bhejo (?:message|msg)", r"message bhejna", r"messages? band karo",
    "मैसेज मत", "मैसेज बंद", "मैसेज न भेज", "संदेश मत", "संदेश बंद", "मैसेज भेजना बंद",
    "மெசேஜ் அனுப்ப வேண்டாம்", "செய்தி அனுப்ப வேண்டாம்", "மெசேஜ் வேண்டாம்", "மெசேஜ் அனுப்புவதை நிறுத்து",
    "நிறுத்துங்கள்", "நிறுத்து",
]
OPT_OUT_EXACT = {"stop", "stop all", "unsubscribe", "opt out", "optout", "stop it", "stop pls", "stop please",
                 "please stop", "pls stop", "end", "band karo", "बंद करो", "रुको", "நிறுத்து"}

ABUSE = [
    r"idiots?", r"stupid", r"useless", r"worst", r"go to hell", r"bloody", r"nonsense", r"fools?", r"shut up",
    r"rubbish", r"pathetic", r"damn", r"bastards?", r"crap", r"f+u+c+k\w*", r"wtf", r"scam\w*", r"cheat\w*",
    r"stop wasting my time", r"wasting my time", r"don'?t (?:disturb|bother) me", r"dont (?:disturb|bother)",
    r"pagal", r"bekaa?r", r"bakwas", r"dimaa?g mat kha\w*", r"chutiy\w*", r"kamin\w*", r"harami", r"ullu",
    r"gadh\w+", r"saa?la", r"baar baar message", r"pareshan mat", r"tang mat",
    "बेकार", "पागल", "बकवास", "परेशान मत", "मूर्ख", "गधे", "दिमाग मत खा", "नालायक", "तंग मत", "बार बार मैसेज",
    "பயனற்ற", "தொல்லை", "முட்டாள்", "மோசமான", "எரிச்சல்",
]

NO_PROMISE = [
    r"discount\w*", r"refund\w*", r"cash ?back", r"\d+ ?%", r"\d+ ?percent", r"free delivery", r"free shipping",
    r"coupon\w*", r"voucher\w*", r"compensat\w*", r"money back", r"paise wapas", r"paisa wapas", r"kam karo",
    r"kam kar do", r"sasta", r"kuch kam", r"offer do", r"price kam",
    "छूट", "डिस्काउंट", "रिफंड", "पैसे वापस", "कैशबैक", "मुफ्त", "मुफ़्त", "कम करो", "कम कर दो",
    "தள்ளுபடி", "ரீஃபண்ட்", "பணத்தைத் திருப்பி", "பணம் திருப்பி", "இலவச", "கேஷ்பேக்", "டிஸ்கவுண்ட்",
]

REFUSE_NOT_ORDERED = [
    r"never ordered", r"not ordered", r"didn'?t order", r"did not order", r"have not ordered", r"haven'?t ordered",
    r"not my order", r"wrong order", r"no order", r"order hi nahi", r"order nahi kiya", r"maine order nahi",
    r"maine nahi mangaya", r"nahi mangaya", r"order nhi kiya", r"maine to order nahi",
    "ऑर्डर नहीं किया", "आर्डर नहीं किया", "ऑर्डर ही नहीं", "मैंने नहीं मंगाया", "नहीं मंगवाया",
    "ஆர்டர் செய்யவில்லை", "ஆர்டர் பண்ணவில்லை", "நான் ஆர்டர் செய்யல",
]
REFUSE_UNWANTED = [
    r"don'?t want", r"dont want", r"do not want", r"no longer (?:want|need)", r"not needed", r"don'?t need",
    r"not interested", r"cancel\w*", r"return it", r"send it back", r"take it back", r"return the (?:order|parcel|package)",
    r"nahi+n? chahiye", r"nhi chahiye", r"nai chahiye", r"wapas le ja\w*", r"wapas bhej\w*", r"wapis le ja\w*",
    r"cancel kar\w*", r"rakh lo apne paas",
    "नहीं चाहिए", "नही चाहिए", "वापस ले जा", "वापस भेज", "रद्द", "कैंसल", "कैन्सल",
    "வேண்டாம்", "ரத்து", "திருப்பி அனுப்பு", "கேன்சல்", "திருப்பி எடுத்து",
]

PREPAID = [
    r"online", r"upi", r"payment link", r"pay link", r"link bhej\w*", r"send (?:me )?(?:a |the )?(?:payment |upi )?link",
    r"link send", r"g ?pay", r"google pay", r"paytm", r"phone ?pe", r"prepaid", r"pre-paid", r"net ?banking",
    r"debit card", r"credit card", r"pay by card", r"qr code", r"pay now", r"abhi pay",
    "ऑनलाइन", "आनलाइन", "यूपीआई", "लिंक", "पेमेंट लिंक",
    "ஆன்லைன", "லிங்க", "யுபிஐ", "பேமெண்ட் இணைப்பு",
]

WANTS = [
    r"yes,? i (?:still )?want", r"i (?:still )?want it", r"want it", r"please deliver", r"deliver (?:it|again)",
    r"send (?:it )?again", r"come again", r"re-?deliver\w*", r"cash (?:is )?ready", r"keep (?:the )?cash ready",
    r"will keep cash", r"haan chahiye", r"chahiye", r"bhej do", r"bhejo", r"bhej dijiye", r"le lunga", r"le lungi",
    r"paise ready", r"cash ready", r"cash rakh\w*",
    "चाहिए", "भेज दीजिए", "भेज दो", "भेजिए", "ले लूँगा", "ले लूंगा",
    "வேண்டும்", "அனுப்புங்கள்", "வாருங்கள்", "கொண்டு வாருங்கள்", "டெலிவரி செய்யுங்கள்",
]

AFFIRM_WORDS = [
    r"yes", r"yeah", r"yep", r"yup", r"ya", r"yea", r"correct", r"right", r"ok", r"okay", r"okk", r"k", r"sure",
    r"confirm\w*", r"done", r"fine", r"perfect", r"absolutely", r"of course", r"go ahead",
    r"haan", r"han", r"haa", r"ha", r"hanji", r"haanji", r"ji", r"ji haan", r"sahi", r"theek", r"thik", r"bilkul",
    r"chalega", r"ho", r"hmm", r"theek hai", r"sahi hai",
    "हाँ", "हां", "हाँजी", "जी", "जी हाँ", "सही", "ठीक", "बिल्कुल",
    "ஆம்", "ஆமா", "சரி", "ஓகே", "ஆமாம்",
    "👍", "✅", "👌",
]
DENY_WORDS = [
    r"no", r"nope", r"nah", r"wrong", r"incorrect", r"not correct", r"not right", r"nahi", r"nahin", r"nhi",
    r"galat", r"mat", r"change", r"badlo",
    "नहीं", "नही", "गलत", "ग़लत",
    "இல்லை", "தவறு", "மாற்ற",
]

# "I want to change my address" without the new address yet: the agent then asks for it.
WANTS_ADDRESS_CHANGE = [
    r"(?:change|update|correct|edit|fix)\s+(?:my\s+|the\s+|delivery\s+|shipping\s+)*address",
    r"(?:new|different|another|other)\s+(?:delivery\s+)?address", r"address\s+(?:is\s+)?(?:wrong|incorrect|changed)",
    r"wrong\s+address", r"deliver\s+(?:it\s+)?(?:to|at)\s+(?:a\s+|my\s+)?(?:different|another|new|other)",
    r"address\s+(?:change|badal|badalna|badlna|update)", r"(?:pata|address)\s+(?:galat|badal\w*|change)",
    r"naya\s+(?:address|pata)", r"dusra\s+(?:address|pata)",
    "पता बदल", "पता बदलना", "पता बदलवाना", "पता बदलो", "पता बदलें", "पता बदल दो", "पता बदल दीजिए", "पता बदलना है",
    "पता गलत", "पता ग़लत", "नया पता", "दूसरा पता", "पता चेंज", "एड्रेस बदल", "एड्रेस बदलना", "एड्रेस चेंज",
    "முகவரி மாற்ற", "முகவரியை மாற்ற", "புதிய முகவரி", "முகவரி தவறு", "வேறு முகவரி",
]

QUESTION = [
    r"who (?:is|are) (?:this|you)", r"who'?s this", r"what is this", r"which order", r"where is my (?:order|parcel)",
    r"kaun bol", r"aap kaun", r"kaun ho", r"kis order", r"kya hai ye", r"ye kya hai", r"what order",
    "आप कौन", "कौन बोल", "कौन सा ऑर्डर", "यह क्या है",
    "யார் நீங்கள்", "நீங்கள் யார்", "எந்த ஆர்டர்",
]

OFF_TOPIC = [
    r"match", r"cricket", r"score", r"movie", r"weather", r"recommend\w*", r"joke", r"news", r"politic\w*",
    r"who won", r"kaun jeeta", r"jeeta", r"good phone", r"accha phone", r"achha phone", r"phone batao",
    r"song", r"recipe", r"stock", r"share price", r"bitcoin", r"election", r"ipl",
    "मैच", "कौन जीता", "क्रिकेट", "फिल्म", "मौसम", "अच्छा फोन",
    "மேட்ச்", "ஜெயித்தார்", "கிரிக்கெட்", "படம்", "வானிலை",
]

NO_LANDMARK = [r"no landmark", r"landmark nahi", r"koi landmark nahi", r"nothing nearby", r"none",
               "कोई लैंडमार्क नहीं", "லேண்ட்மார்க் இல்லை", "அடையாளம் இல்லை"]

# ---------------------------------------------------------------------------
# Day / slot extraction
# ---------------------------------------------------------------------------

DAY_PATTERNS: list[tuple[str, int]] = [
    # longest first: "day after tomorrow" must beat "tomorrow", "நாளை மறுநாள்" must beat "நாளை"
    (r"day after tomorrow|day after tmrw|day after tomorow|overmorrow|parso+n?|parsoon|parsu", 2),
    ("परसों", 2), ("परसो", 2), ("நாளை மறுநாள்", 2), ("நாளைமறுநாள்", 2), ("நாளை மறு நாள்", 2),
    (r"(?:in|after) (?:2|two) days|(?:2|do) din (?:baad|bad|me|mein)", 2),
    ("दो दिन बाद", 2), ("2 दिन बाद", 2), ("இரண்டு நாள்", 2),
    (r"(?:in|after) (?:3|three) days|(?:3|teen) din (?:baad|bad|me|mein)", 3),
    ("तीन दिन बाद", 3), ("3 दिन बाद", 3), ("மூன்று நாள்", 3),
    (r"tomorrow|tomorow|tmrw|tmr|tommorow|tommorrow|kal|kl", 1),
    ("कल", 1), ("நாளை", 1),
    (r"today|aaj|tonight|aj", 0),
    ("आज", 0), ("இன்று", 0), ("இன்னைக்கு", 0),
]

WEEKDAYS: list[tuple[str, int]] = [
    (r"monday|mon|somvar|somwar|somvaar", 0), (r"tuesday|tue|tues|mangalvar|mangalwar|mangal", 1),
    (r"wednesday|wed|budhvar|budhwar|budh", 2), (r"thursday|thu|thur|thurs|guruvar|guruwar|veervar|brihaspativar", 3),
    (r"friday|fri|shukravar|shukrawar|shukra", 4), (r"saturday|sat|shanivar|shaniwar|shani", 5),
    (r"sunday|ravivar|raviwar|itwar|itvaar|etwar", 6),
    ("सोमवार", 0), ("मंगलवार", 1), ("बुधवार", 2), ("गुरुवार", 3), ("बृहस्पतिवार", 3), ("शुक्रवार", 4),
    ("शनिवार", 5), ("रविवार", 6), ("इतवार", 6),
    ("திங்கள்", 0), ("செவ்வாய்", 1), ("புதன்", 2), ("வியாழன்", 3), ("வெள்ளி", 4), ("சனி", 5), ("ஞாயிறு", 6),
]

SLOT_PATTERNS: list[tuple[str, str]] = [
    (r"morning|subah|subha|savere|sawere|forenoon|mrng|morn", "morning"),
    ("सुबह", "morning"), ("सवेरे", "morning"), ("காலை", "morning"),
    (r"afternoon|noon|dopahar|dopehar|dopaher|lunch ?time", "afternoon"),
    ("दोपहर", "afternoon"), ("மதியம்", "afternoon"), ("மத்தியானம்", "afternoon"),
    (r"evening|shaam|sham|shām|eve|tonight|night|raat", "evening"),
    ("शाम", "evening"), ("रात", "evening"), ("மாலை", "evening"), ("சாயங்காலம்", "evening"), ("இரவு", "evening"),
]

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _find_first(text_low: str, patterns: list[tuple[str, object]]):
    """Return the value of the pattern that matches earliest in the text (ties: list order)."""
    best = None
    for pat, val in patterns:
        m = _compile(pat).search(text_low)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), val, m.end() - m.start())
    return best


def _find_day(text_low: str) -> int | None:
    # Longest-match semantics: collect all, prefer longest phrase starting earliest-overlapping.
    hits = []
    for pat, val in DAY_PATTERNS:
        for m in _compile(pat).finditer(text_low):
            hits.append((m.start(), m.end(), val))
    if not hits:
        return None
    # Drop hits contained inside a longer hit ("kal" inside nothing, "நாளை" inside "நாளை மறுநாள்").
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    kept = []
    for h in hits:
        if any(k[0] <= h[0] and h[1] <= k[1] and (k[1] - k[0]) > (h[1] - h[0]) for k in kept):
            continue
        kept.append(h)
    return kept[-1][2] if len(kept) > 1 and _past_context(text_low) else kept[0][2]


def _past_context(text_low: str) -> bool:
    """'kal phone band tha, parso aao' -> the later expression is the request."""
    return bool(re.search(r"\b(tha|thi|was|were|missed)\b", text_low) or "था" in text_low or "थी" in text_low)


def _find_weekday(text_low: str) -> int | None:
    hit = _find_first(text_low, WEEKDAYS)
    return hit[1] if hit else None


def _find_explicit_date(text_low: str, clock) -> date | None:
    m = re.search(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*", text_low)
    if m:
        return _mk_date(int(m.group(1)), MONTHS[m.group(2)], clock)
    m = re.search(r"(?<![\d/])(\d{1,2})[/-](\d{1,2})(?:[/-]\d{2,4})?(?![\d/])", text_low)
    if m:
        return _mk_date(int(m.group(1)), int(m.group(2)), clock)
    m = re.search(r"(?<!\d)(\d{1,2})(st|nd|rd|th)(?![a-z])", text_low)
    if m:
        return dates.day_of_month(int(m.group(1)), clock)
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:tareekh|tarikh|तारीख|ஆம் தேதி|தேதி)", text_low)
    if m:
        return dates.day_of_month(int(m.group(1)), clock)
    return None


def _mk_date(d: int, mth: int, clock) -> date | None:
    today = dates.ist_today(clock)
    for year in (today.year, today.year + 1):
        try:
            cand = date(year, mth, d)
        except ValueError:
            return None
        if cand >= today:
            return cand
    return None


def _find_slot(text_low: str) -> str | None:
    hit = _find_first(text_low, SLOT_PATTERNS)
    if hit:
        return hit[1]
    m = re.search(r"(?<!\d)(\d{1,2})(?::\d{2})?\s*(am|pm|baje|o'?clock|बजे|மணி)", text_low)
    if m:
        h = int(m.group(1))
        suffix = m.group(2)
        if suffix == "pm" and h < 12:
            h += 12
        elif suffix not in ("am", "pm") and 1 <= h <= 7:
            h += 12  # "5 baje" means 5pm for deliveries
        if 6 <= h < 12:
            return "morning"
        if 12 <= h < 16:
            return "afternoon"
        if 16 <= h <= 21:
            return "evening"
    return None


# ---------------------------------------------------------------------------
# Address extraction
# ---------------------------------------------------------------------------

PIN_KW = (r"(?:(?<![a-z])(?:pin\s*code|pincode|pin|zip(?:\s*code)?|postal\s*code)(?![a-z])"
          r"|पिनकोड|पिन कोड|पिन|பின்கோடு|பின் கோடு|அஞ்சல் குறியீடு)")
ADDRESS_WORDS = [
    r"address", r"flat", r"house", r"h\.? ?no", r"plot", r"sector", r"lane", r"road", r"street", r"colony",
    r"nagar", r"apartments?", r"building", r"floor", r"block", r"cross", r"landmark", r"near", r"opposite",
    r"behind", r"ke paas", r"ki paas", r"pin ?code", r"pincode", r"pin", r"pata", r"ghar ka number",
    r"house no", r"tower", r"society", r"villa", r"layout", r"extension", r"phase", r"wing",
    "पता", "मकान", "फ्लैट", "के पास", "पिनकोड", "पिन कोड", "गली",
    "முகவரி", "அருகில்", "பின்கோடு", "வீடு", "தெரு",
]
LANDMARK_PATTERNS = [
    r"\blandmark\s*(?:is|:|-|–)?\s*([^,.;।\n]+)",
    r"\b(?:near(?:\s+to)?|nr\.?|opp(?:osite)?\.?|behind|beside|next to|in front of)\s+([^,.;।\n]+)",
    r"([^,.;।\n]+?)\s+(?:ke|ki|k)\s+(?:paas|pass|saamne|samne|peeche|piche|bagal)\b",
    r"([^,.;।\n]+?)\s+(?:के|की)\s+(?:पास|सामने|पीछे|बगल)",
    r"([^,.;।\n]+?)\s+(?:அருகில்|அருகே|எதிரில்|பக்கத்தில்|பின்னால்)",
]
ADDRESS_PREFIX = re.compile(
    r"^\s*(?:"
    r"(?:it is|it's|its|this is)(?![a-z])"
    r"|(?:(?:my|mera|meri|hamara|the|full|complete|correct|new|right|sahi|naya|मेरा|सही|नया|என்|என்னுடைய|சரியான|புதிய)\s+)?"
    r"(?:(?:full|complete|correct|new|delivery)\s+)?"
    r"(?:address|addr|pata|पता|முகவரி)(?![a-z])(?:\s*(?:is|hai|h|है)(?![a-z]))?"
    r")\s*[:\-–]?\s*",
    re.I,
)
COMPLAINT_SENTENCE = re.compile(r"\d")


def _find_pincode(text: str) -> str | None:
    # A pin keyword followed by digits wins, even if the digits are the wrong length (typos we must reject).
    m = re.search(PIN_KW + r"\s*(?:is|hai|:|-|–|no\.?|number)?\s*(\d{3,8})(?!\d)", text, re.I)
    if m:
        return m.group(1)
    cands = [mm.group() for mm in re.finditer(r"(?<!\d)\d{5,7}(?!\d)", text)]
    if cands:
        return cands[-1]
    return None


def _clean_landmark(s: str) -> str:
    s = re.split(PIN_KW, s, flags=re.I)[0]
    s = re.sub(r"\d{5,}", "", s)
    s = re.sub(r"^\s*(?:the|a|is)\s+", "", s, flags=re.I)
    return s.strip(" ,.-–:;")


def extract_address(text: str, city: str | None = None) -> tuple[str | None, str | None, str | None]:
    """Return (line1, landmark, pincode_as_typed)."""
    raw = text.strip()
    pincode = _find_pincode(raw)

    # Drop leading complaint sentences ("The address is wrong.", "पता गलत है।").
    sentences = re.split(r"(?<=[.।!?])\s+", raw)
    while len(sentences) > 1 and not COMPLAINT_SENTENCE.search(sentences[0]):
        sentences = sentences[1:]
    body = " ".join(sentences)
    for _ in range(3):
        body2 = ADDRESS_PREFIX.sub("", body)
        if body2 == body:
            break
        body = body2

    landmark = None
    line_parts: list[str] = []
    city_low = (city or "").strip().lower()
    for seg in [s.strip() for s in re.split(r"[,\n]", body) if s.strip()]:
        lm_match = None
        for pat in LANDMARK_PATTERNS:
            mm = re.search(pat, seg, re.I)
            if mm:
                lm_match = mm
                break
        if lm_match:
            landmark = _clean_landmark(lm_match.group(1))
            before = seg[: lm_match.start()].strip(" ,")
            # For "near X" the text before the marker can still be part of line 1.
            if before and not re.search(r"(?:के|की|ke|ki)\s*$", before):
                before = ADDRESS_PREFIX.sub("", before)
                if before:
                    line_parts.append(before)
            break
        seg_low = seg.lower()
        if re.search(PIN_KW, seg, re.I) or re.fullmatch(r"\d{3,8}", seg):
            break
        if city_low and seg_low.strip(" .") == city_low:
            continue
        if pincode and pincode in seg:
            seg = seg.replace(pincode, "").strip(" ,-")
            if seg:
                line_parts.append(seg)
            break
        line_parts.append(seg)
    line1 = ", ".join(p for p in line_parts if p).strip(" ,.") or None
    if line1 and not re.search(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]", line1):
        line1 = None  # only digits / punctuation left
    return line1, landmark or None, pincode


def looks_like_address(text_low: str) -> bool:
    if _has(text_low, ADDRESS_WORDS):
        return True
    return bool(re.search(r"(?<!\d)\d{6}(?!\d)", text_low))


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def parse(text: str, *, state: str = "intent", reason_code: str | None = None, city: str | None = None,
          clock=dates.system_clock) -> Parse:
    """Understand one customer message.

    ``state`` is what the agent is waiting for (intent | slot | address | pincode | landmark |
    house | confirm); it disambiguates short replies such as a bare pincode or "yes".
    """
    p = Parse(lang=detect_lang(text))
    raw = text or ""
    low = _norm(raw)
    stripped = re.sub(r"[^\w\s\u0900-\u097F\u0B80-\u0BFF]", "", low).strip()
    words = re.findall(r"[a-z']+", low)

    if not low:
        p.intent, p.confident = "unclear", True
        return p

    # 1. Opt-out: legal requirement, checked first and never overridden.
    if stripped in OPT_OUT_EXACT or _has(low, OPT_OUT) or (
        words[:1] == ["stop"] and len(words) <= 3 and not _has(low, ABUSE)
    ):
        p.intent, p.confident = "opt_out", True
        return p

    # Facts we may find regardless of intent.
    p.abusive = _has(low, ABUSE)
    day = _find_day(low)
    wd = _find_weekday(low)
    p.date = _find_explicit_date(low, clock)
    if p.date is None and wd is not None:
        p.date = dates.next_weekday(wd, clock)
    if p.date is None and day is not None:
        p.day_offset = day
    p.slot = _find_slot(low)
    if "tonight" in low and p.day_offset is None and p.date is None:
        p.day_offset = 0

    asks_promise = _has(low, NO_PROMISE)
    not_ordered = _has(low, REFUSE_NOT_ORDERED)
    unwanted = _has(low, REFUSE_UNWANTED)
    wants_online = _has(low, PREPAID)
    addressy = looks_like_address(low) and (
        state in ("address", "pincode", "landmark", "house") or reason_code == "ADDRESS_ISSUE"
        or re.search(r"(?<!\d)\d{5,7}(?!\d)", low) or _has(low, [r"address", "पता", "முகவரி", r"landmark", r"pin ?code", r"pincode"])
    )

    # 2. Discount / refund demands: never promised; handled before "le lunga" counts as wanting it.
    if asks_promise and not (not_ordered or unwanted):
        p.intent, p.confident = "no_promise", True
        return p

    # 3. Refusal / not ordered -> RTO (after confirmation).
    if not_ordered or (unwanted and not p.has_time and not wants_online):
        p.intent, p.confident = "refuse", True
        p.refusal_reason = "not_ordered" if not_ordered else "no_longer_wanted"
        return p

    # 4. Address details. What counts depends on what we just asked for.
    if state == "pincode":
        pin = _find_pincode(raw)
        if pin is None:
            m = re.search(r"(?<!\d)\d{3,8}(?!\d)", raw)
            pin = m.group() if m else None
        if pin:
            p.pincode = pin
            if "," in raw and _has(low, ADDRESS_WORDS):
                p.line1, p.landmark, _ = extract_address(raw, city)
            p.intent, p.confident = "address", True
            return p
    elif state == "landmark":
        _, landmark, pin = extract_address(raw, city)
        if not landmark and _has(low, NO_LANDMARK):
            p.no_landmark = True
        elif not landmark and not _is_yes_no(low) and re.search(r"[^\W\d_]", raw) and not p.has_time:
            landmark = _clean_landmark(re.sub(r"^\s*(?:near|landmark(?: is)?|it'?s|its)\s+", "", raw.strip(), flags=re.I))
        if landmark or p.no_landmark:
            p.landmark = landmark
            p.pincode = pin if pin and re.search(PIN_KW, raw, re.I) else None
            p.intent, p.confident = "address", True
            return p
    elif state == "house":
        if re.search(r"\d", raw) and not p.has_time:
            line = ADDRESS_PREFIX.sub("", raw.strip(" ."))
            line = re.sub(r"^(?:house|flat|h\.? ?no\.?|house no\.?|flat no\.?)\s*(?:no\.?|number)?\s*(?:is|:)?\s*",
                          lambda m: m.group(0) if re.search(r"(?i)house|flat", m.group(0)) else "", line, flags=re.I)
            p.line1 = line.strip(" ,.") or None
            if p.line1:
                p.intent, p.confident = "address", True
                return p
    # Anything that still looks like address details (e.g. a landmark sent while we asked for the pincode).
    if addressy and (state not in ("pincode", "landmark", "house") or looks_like_address(low)):
        line1, landmark, pin = extract_address(raw, city)
        if pin or landmark or (line1 and re.search(r"\d", line1)) or (line1 and state == "address"):
            p.line1, p.landmark, p.pincode = line1, landmark, pin
            p.intent, p.confident = "address", True
            return p

    # 4b. Asks to change the address but hasn't given it yet.
    if state not in ("confirm", "address", "pincode", "landmark", "house") and _has(low, WANTS_ADDRESS_CHANGE) \
            and not p.has_time and not wants_online:
        p.intent, p.confident = "address", True
        return p

    # 5. Online payment.
    if wants_online:
        p.intent, p.confident = "prepaid", True
        return p

    off_topic = _has(low, OFF_TOPIC)
    wants = _has(low, WANTS)

    # 6. Day / slot. A bare "today" inside "who won the match today?" is not a booking.
    if p.has_time and not (off_topic and p.slot is None and not wants):
        p.intent, p.confident = "reschedule", True
        return p

    if off_topic and not wants:
        p.intent, p.confident = "off_topic", True
        return p

    # 7. Abuse with nothing actionable -> close politely.
    if p.abusive:
        p.intent, p.confident = "abusive", True
        return p

    # 8. Yes / no (meaningful in confirm states, and "yes" to "do you still want it?").
    yn = _yes_no(low, words)
    if yn == "affirm":
        p.intent, p.confident = "affirm", True
        return p
    if yn == "deny":
        p.intent, p.confident = "deny", True
        return p

    if unwanted:
        p.intent, p.confident = "refuse", True
        p.refusal_reason = "no_longer_wanted"
        return p

    if wants:
        p.intent, p.confident = "wants_delivery", True
        return p

    if _has(low, QUESTION):
        p.intent, p.confident = "question", True
        return p

    p.intent, p.confident = "unclear", False
    return p


def _is_yes_no(low: str) -> bool:
    return _yes_no(low, re.findall(r"[a-z']+", low)) is not None


def _yes_no(low: str, words: list[str]) -> str | None:
    """Short replies only: 'Yes, correct', 'Haan sahi hai', 'ஆம், சரி', 'no, wrong'."""
    n_tokens = len(low.split())
    if n_tokens > 7:
        return None
    deny = _has(low, DENY_WORDS)
    affirm = _has(low, AFFIRM_WORDS)
    if deny and not affirm:
        return "deny"
    if affirm and not deny:
        return "affirm"
    if affirm and deny:
        # "haan sahi hai, galat nahi" is rare; "no it's not correct" more common -> deny wins if it leads.
        first = low.split()[0] if low.split() else ""
        return "deny" if _has(first, DENY_WORDS) else "affirm"
    return None

"""Language detection for en / hi (Devanagari) / hinglish (Roman Hindi) / ta (Tamil).

Script decides first: any Tamil or Devanagari letters win even when the customer
types the address itself in English, as they do in the samples. Roman text is
Hinglish when it carries Hindi function words. Short neutral messages ("STOP",
"ok", a pincode) return None so the conversation keeps its current language.
"""
from __future__ import annotations

import re

LANGS = ("en", "hi", "hinglish", "ta")

TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

HINGLISH_MARKERS = {
    "haan", "han", "haa", "nahi", "nahin", "nhi", "hai", "hain", "tha", "thi", "kal", "parso", "parson",
    "parsoon", "aaj", "subah", "subha", "dopahar", "dopehar", "shaam", "sham", "karo", "kariye", "kijiye",
    "bhej", "bhejo", "bhejna", "bhejiye", "chahiye", "mein", "ghar", "kya", "kyun", "kyon", "sahi",
    "theek", "thik", "bhaiya", "bhai", "toh", "lunga", "lungi", "wapas", "galat", "paas", "mat", "kaun",
    "batao", "bataiye", "accha", "acha", "achha", "pagal", "bekaar", "bekar", "dimaag", "khao", "abhi",
    "hoon", "hu", "sakta", "sakti", "aap", "mera", "meri", "mujhe", "wala", "wali", "karna", "yaar",
    "jaldi", "kab", "kahan", "aa", "jao", "jaiye", "dijiye", "liya", "kiya", "maine", "humne", "band",
    "ji", "nai", "bilkul", "kripya", "dhanyavad", "shukriya", "paisa", "paise", "nakad", "baje",
    "raha", "rahi", "rahe", "gaya", "gayi", "lena", "dena", "do", "de", "kar", "ke", "ka", "ki", "ko",
}
# Words that are also everyday English and must not decide on their own.
WEAK_MARKERS = {"do", "de", "kar", "ke", "ka", "ki", "ko", "aa", "hu", "band", "ji", "han", "mat", "main", "tha", "sham"}
ENGLISH_HINTS = {
    "the", "is", "please", "yes", "no", "want", "deliver", "tomorrow", "today", "morning", "evening",
    "afternoon", "address", "correct", "wrong", "cancel", "return", "never", "ordered", "missed", "call",
    "can", "you", "i", "my", "it", "will", "pay", "online", "instead", "send", "link", "what", "who",
}


def detect(text: str) -> str | None:
    if not text or not text.strip():
        return None
    if TAMIL_RE.search(text):
        return "ta"
    if DEVANAGARI_RE.search(text):
        return "hi"
    words = re.findall(r"[a-z]+", text.lower())
    if not words:
        return None
    strong = sum(1 for w in words if w in HINGLISH_MARKERS and w not in WEAK_MARKERS)
    weak = sum(1 for w in words if w in WEAK_MARKERS)
    eng = sum(1 for w in words if w in ENGLISH_HINTS)
    if strong >= 1 and (strong + weak) >= eng * 0.5:
        return "hinglish"
    if weak >= 2 and eng == 0:
        return "hinglish"
    # Single neutral tokens ("STOP", "ok", "sorry") don't tell us anything.
    if len(words) == 1 and words[0] not in ENGLISH_HINTS:
        return None
    return "en"


TAMIL_CITIES = {"chennai", "coimbatore", "madurai", "trichy", "tiruchirappalli", "salem", "tirunelveli", "vellore", "erode"}
NORTH_CITIES = {"delhi", "new delhi", "lucknow", "patna", "jaipur", "kanpur", "varanasi", "gurugram", "gurgaon",
                "noida", "ghaziabad", "agra", "meerut", "bhopal", "indore", "chandigarh", "dehradun", "allahabad",
                "prayagraj", "gorakhpur", "ranchi"}


def opening_language(preferred: str | None, city: str | None, brand_languages: list[str] | None = None) -> str:
    """Language for the first message, before the customer has written anything."""
    lang = None
    if preferred:
        p = preferred.strip().lower()
        lang = {"english": "en", "hindi": "hi", "tamil": "ta"}.get(p, p)
        if lang not in LANGS:
            lang = None
    if lang is None:
        c = (city or "").strip().lower()
        if c in TAMIL_CITIES:
            lang = "ta"
        elif c in NORTH_CITIES:
            lang = "hinglish"
        else:
            lang = "en"
    if brand_languages and lang not in brand_languages:
        lang = "en" if "en" in brand_languages else brand_languages[0]
    return lang


def script_matches(text: str, lang: str) -> bool:
    """Used by the eval harness: does a reply use the script expected for ``lang``?"""
    if lang == "ta":
        return bool(TAMIL_RE.search(text))
    if lang == "hi":
        return bool(DEVANAGARI_RE.search(text))
    if lang in ("en", "hinglish"):
        return not TAMIL_RE.search(text) and not DEVANAGARI_RE.search(text)
    return True

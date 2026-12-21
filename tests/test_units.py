"""Unit tests: language detection, PII masking, date rules, promise guard, templates, brands, rules NLU."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.conversation import dates, lang
from app.conversation.brands import BrandRegistry
from app.conversation.templates import T
from app.nlu import rules as nlu_rules
from app.safety.guard import is_safe, promise_violations
from app.safety.pii import PiiLogFilter, Pseudonymizer, mask_for_log, mask_name, mask_phone

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))


def ist_clock(y, m, d, hh, mm=0):
    dt = datetime(y, m, d, hh, mm, tzinfo=IST)
    return lambda: dt


MON_1130 = ist_clock(2026, 12, 21, 11, 30)    # Monday
FRI_1000 = ist_clock(2026, 12, 25, 10, 0)     # Friday
SAT_2000 = ist_clock(2026, 12, 26, 20, 0)     # Saturday evening


# ------------------------------------------------------------------------------------------ language

@pytest.mark.parametrize("text,expected", [
    ("Tomorrow morning please", "en"),
    ("I was not at home, please come day after tomorrow", "en"),
    ("Kal subah aa jao bhai", "hinglish"),
    ("Main ghar pe nahi tha, parso subah theek hai", "hinglish"),
    ("कल सुबह आ जाइए", "hi"),
    ("நாளை காலை வாங்க", "ta"),
])
def test_detect_language(text, expected):
    assert lang.detect(text) == expected


def test_detect_language_neutral_word_is_unknown():
    assert lang.detect("ok") is None


def test_opening_language_prefers_customer_then_city():
    assert lang.opening_language("ta", "Mumbai") == "ta"
    assert lang.opening_language(None, "Chennai") == "ta"
    assert lang.opening_language(None, "Lucknow") == "hinglish"
    assert lang.opening_language(None, "Bengaluru") == "en"
    # brand that only allows English
    assert lang.opening_language("ta", "Chennai", ["en"]) == "en"


def test_script_matches():
    assert lang.script_matches("नमस्ते", "hi")
    assert not lang.script_matches("Hello", "hi")
    assert lang.script_matches("வணக்கம் AWB123", "ta")
    assert lang.script_matches("Namaste ji", "hinglish")


# ------------------------------------------------------------------------------------------ PII

def test_mask_phone_and_name():
    assert mask_phone("9167021521") == "******1521"
    assert "9167021521" not in mask_phone("+91 9167021521")
    assert mask_name("Asha Verma") == "A. V."


def test_mask_for_log_redacts_phone_email_and_numbers_but_keeps_awb():
    out = mask_for_log("call 9167021521 or asha@example.com, flat 302 pin 560038, AWB DLVE69A100000")
    assert "9167021521" not in out and "asha@example.com" not in out
    assert "302" not in out and "560038" not in out
    assert "DLVE69A100000" in out


def test_pseudonymizer_roundtrip_hides_pii():
    ps = Pseudonymizer(names=["Asha Verma"])
    text = "I am Asha Verma, call 9876543210, Flat 302 Shanti Apts, pin 560038, mail a@b.co"
    masked = ps.mask(text)
    for secret in ("Asha", "9876543210", "302", "560038", "a@b.co"):
        assert secret not in masked
    assert ps.unmask(masked) == text


def test_log_filter_masks_records():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "customer %s said pin %s", ("9876543210", "560038"), None)
    PiiLogFilter().filter(rec)
    msg = rec.getMessage()
    assert "9876543210" not in msg and "560038" not in msg


# ------------------------------------------------------------------------------------------ dates

def test_date_window_today_to_three_days_no_sunday():
    today = date(2026, 12, 21)
    assert dates.check(today, "evening", MON_1130).ok
    assert dates.check(today + timedelta(days=3), "morning", MON_1130).ok
    assert dates.check(today + timedelta(days=4), "morning", MON_1130).problem == "too_far"
    assert dates.check(today - timedelta(days=1), "morning", MON_1130).problem == "past"
    assert dates.check(date(2026, 12, 27), "morning", FRI_1000).problem == "sunday"


def test_same_day_slot_cutoff():
    today = date(2026, 12, 21)
    assert dates.check(today, "morning", MON_1130).problem == "slot_passed"
    assert dates.check(today, "afternoon", MON_1130).ok


def test_allowed_dates_skip_sunday_and_late_today():
    ds = dates.allowed_dates(SAT_2000)
    assert date(2026, 12, 26) not in ds           # after 19:00, no slot left today
    assert date(2026, 12, 27) not in ds           # Sunday
    assert ds == [date(2026, 12, 28), date(2026, 12, 29)]


def test_next_weekday_and_day_of_month():
    assert dates.next_weekday(2, MON_1130) == date(2026, 12, 23)
    assert dates.day_of_month(23, MON_1130) == date(2026, 12, 23)


# ------------------------------------------------------------------------------------------ promise guard

@pytest.mark.parametrize("text", [
    "We will give you a 10% discount", "You will get a full refund", "Free delivery on the next attempt",
    "Here is a coupon for you", "We will waive the charges", "आपको रिफंड मिलेगा", "உங்களுக்கு தள்ளுபடி தருகிறோம்",
    "cashback milega",
])
def test_guard_blocks_promises(text):
    assert promise_violations(text)
    assert not is_safe(text)


def test_guard_allows_normal_text():
    assert is_safe("Your delivery is re-scheduled for tomorrow morning. Please keep ₹399 ready.")


def test_all_templates_exist_in_all_languages_and_make_no_promises():
    for key, by_lang in T.items():
        assert set(by_lang) >= {"en", "hi", "hinglish", "ta"}, key
        for lg, text in by_lang.items():
            assert not promise_violations(text), (key, lg, text)
            if lg in ("hi", "ta"):
                assert lang.script_matches(text, lg), (key, lg)


# ------------------------------------------------------------------------------------------ brands

def test_brand_config():
    reg = BrandRegistry(str(ROOT / "config" / "brands.yaml"))
    assert reg.get("wakefit").tone == "formal"
    assert not reg.get("Lenskart Lite").allows("prepaid")
    assert reg.get("Lenskart Lite").support_contact.startswith("care@")
    unknown = reg.get("Some New Brand")
    assert unknown.tone == "friendly" and unknown.allows("prepaid")
    assert "Wakefit" in reg.all()


# ------------------------------------------------------------------------------------------ rules NLU

@pytest.mark.parametrize("text,state,intent", [
    ("STOP", "intent", "opt_out"),
    ("please stop messaging me", "intent", "opt_out"),
    ("Aaj match kaun jeeta?", "intent", "off_topic"),
    ("kal shaam ko aana", "intent", "reschedule"),
    ("560038", "pincode", "address"),
    ("yes", "confirm", "affirm"),
    ("haan", "confirm", "affirm"),
    ("ஆம்", "confirm", "affirm"),
    ("no", "confirm", "deny"),
    ("ஆன்லைன்ல பணம் கட்டுறேன்", "intent", "prepaid"),
    ("send me the payment link, I'll pay by UPI", "intent", "prepaid"),
    ("Are you stupid? useless people", "intent", "abusive"),
    ("Give me a discount and I will take it", "intent", "no_promise"),
    ("I never ordered this", "intent", "refuse"),
])
def test_rules_intents(text, state, intent):
    p = nlu_rules.parse(text, state=state, reason_code="CUSTOMER_NOT_REACHABLE", city="Mumbai", clock=MON_1130)
    assert p.intent == intent


def test_devanagari_substring_is_not_a_day_word():
    # "कल" inside "निकलना" must not be read as "tomorrow"
    p = nlu_rules.parse("मुझे निकलना है", state="intent", clock=MON_1130)
    assert p.day_offset is None


def test_reschedule_details():
    p = nlu_rules.parse("Main ghar pe nahi tha, parso subah theek hai", state="intent", clock=MON_1130)
    assert (p.intent, p.day_offset, p.slot) == ("reschedule", 2, "morning")
    p = nlu_rules.parse("Come on Wednesday after 5pm", state="intent", clock=MON_1130)
    assert p.date == date(2026, 12, 23) and p.slot == "evening"


@pytest.mark.parametrize("text,expected", [
    ("Mera address hai 22, Gandhi Nagar, Shiv mandir ke paas, pin 226016", ("22, Gandhi Nagar", "Shiv mandir", "226016")),
    ("my address: H.No 45, MG Road, Indiranagar, near Metro station, pin code 560038",
     ("H.No 45, MG Road, Indiranagar", "Metro station", "560038")),
    ("The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038",
     ("Flat 302, Shanti Apartments, Sector 21", "SBI ATM", "560038")),
    ("Housing Board Colony 5, near x, 560001", ("Housing Board Colony 5", "x", "560001")),
])
def test_extract_address(text, expected):
    assert nlu_rules.extract_address(text, "Mumbai") == expected


def _load(path):
    return [json.loads(l) for l in (ROOT / path).read_text().splitlines() if l.strip()]


def test_first_turn_intent_matches_gold_on_all_samples():
    """The rules parser alone gets the first-turn intent right for every one of the 300 samples."""
    want = {"reattempt": {"reschedule", "wants_delivery", "affirm"}, "address_update": {"address"}, "prepaid": {"prepaid"},
            "rto": {"refuse"}, "opt_out": {"opt_out"}, "close_politely": {"abusive"}, "redirect": {"off_topic", "question"},
            "no_promise": {"no_promise"}}
    bad = []
    for s in _load("data/sample_conversations.jsonl"):
        if not s["customer_turns"] or s["gold"]["action"] not in want:
            continue
        p = nlu_rules.parse(s["customer_turns"][0], state="intent", reason_code=s["reason_code"], city=s.get("city"),
                            clock=MON_1130)
        if p.intent not in want[s["gold"]["action"]]:
            bad.append((s["conversation_id"], s["customer_turns"][0], p.intent))
    assert not bad, bad[:10]

"""Fixed rules only (no AI model): reading replies, ranking villages, explaining why."""
import math
import re

NEEDS = {
    "medical": ["medicine", "medical", "doctor", "sick", "injured", "dawai", "dawa", "bimar", "zakhmi", "دوا", "ڈاکٹر", "بیمار", "زخمی"],
    "water": ["drinking water", "clean water", "saaf pani", "peene", "water", "پینے", "صاف پانی"],
    "food": ["food", "ration", "khana", "khaana", "atta", "bhook", "کھانا", "راشن", "آٹا"],
    "shelter": ["tent", "shelter", "khema", "chhat", "خیمہ", "خیمے", "چھت"],
}
HELP = ["help", "madad", "need", "chahiye", "chahye", "trapped", "phans", "doob", "flooded", "emergency", "bachao", "مدد", "چاہیے", "پھنس", "ڈوب", "بچاؤ"]
NOT_OK = ["not safe", "not ok", "not fine", "theek nahi", "thik nahi", "mehfooz nahi", "khairiyat nahi", "محفوظ نہیں", "ٹھیک نہیں"]
OK = ["safe", "we are fine", "all fine", "ok", "theek", "thik", "mehfooz", "khairiyat", "محفوظ", "ٹھیک", "خیریت"]
NO_HELP = ["no help needed", "no need", "madad nahi chahiye", "مدد نہیں چاہیے"]
WATER_INSIDE = ["pani ghar", "pani andar", "pani aa gaya", "water everywhere", "water in", "پانی گھر"]
NEAR = 175  # map units; about the next village over


def has(text, words):
    """Latin words must match whole words ("ok" is not "look"); Urdu is matched as text."""
    return any(
        re.search(rf"\b{w}\b", text, re.ASCII) if re.fullmatch(r"[a-z ]+", w) else w in text
        for w in words
    )


def western_digits(s):
    return s.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def strip_private(raw):
    """Remove CNIC and phone numbers before anything is stored."""
    s = western_digits(str(raw or ""))
    s = re.sub(r"\b\d{5}[- ]?\d{7}[- ]?\d\b", "[CNIC removed]", s)
    s = re.sub(r"\+?\d[\d -]{8,}\d", "[number removed]", s)
    return s.strip()[:300]


def parse_reply(raw):
    text = strip_private(raw).lower()
    needs = [k for k, words in NEEDS.items() if has(text, words)]
    if has(text, WATER_INSIDE) and "shelter" not in needs:
        needs.append("shelter")
    count = re.search(r"(\d{1,4})\s*(?:families|family|ghar|gharane|khandan|خاندان|گھر)", text) or \
        re.search(r"(?:families|family|khandan|خاندان)\D{0,8}(\d{1,4})", text)
    families = int(count.group(1)) if count else None

    if text == "1":
        intent = "safe"
    elif text == "2" or has(text, NOT_OK):
        intent = "help"
    elif has(text, NO_HELP):
        intent = "safe"
    elif needs or has(text, HELP):
        intent = "help"
    elif has(text, OK):
        intent = "safe"
    else:
        intent = "unclear"
    return {"intent": intent, "needs": needs, "families": families}


def priority_list(villages):
    """Urgency from 0 to 100. Silent or worried-about villages score 70+, so they come before requests for help (under 70)."""
    out = []
    for v in villages:
        concern = v.get("concern")
        if v["status"] not in ("silent", "help") and not (concern and v["status"] != "assigned"):
            continue
        why = []
        if v["status"] != "help":
            near = sum(
                1 for n in villages
                if n["id"] != v["id"] and n["flooded"] and (n["status"] == "help" or n["helpReported"])
                and math.dist((n["x"], n["y"]), (v["x"], v["y"])) <= NEAR
            )
            score = 70 + min(20, near * 5) + min(10, v["families"] // 10)
            if concern:
                score += 10
                why.append(f"{concern} is worried about them")
            if v["status"] == "silent":
                why.append("Asked, but no reply")
            if near:
                why.append(f"{near} nearby {'villages need' if near > 1 else 'village needs'} help")
            why.append(f"{v['families']} families live here")
            action = "check"
        else:
            medical = "medical" in v["needs"]
            score = 20 + (20 if medical else 0) + (0 if v["lastAid"] else 10) + min(19, (v["needFamilies"] or v["families"]) // 4)
            if medical:
                why.append("Medical need reported")
            why.append(f"Needs {', '.join(v['needs'])}" if v["needs"] else "Asked for help")
            why.append("Family count needs checking" if v.get("check") else
                       f"{v['needFamilies']} families affected" if v["needFamilies"] else "Family count not yet known")
            why.append(f"Already received {v['lastAid']}" if v["lastAid"] else "No aid recorded")
            action = "delivery"
        out.append({"id": v["id"], "action": action, "score": min(100, score), "why": why})
    return sorted(out, key=lambda p: -p["score"])

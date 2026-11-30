"""When the v2 flow must abstain: the documents do not cover the message, or the draft says something
its cited passages do not.

No storage and no network, so the service and the retrieval evaluation run exactly the same code.
Version 1 does not use this module; Pipeline.run is unchanged.

Every check is a pattern check. It errs towards abstaining, and it has known holes:
- A price or date only has to appear somewhere in the cited passages. "Tema costs GHS 25" passes if
  the cited passage lists GHS 25 for another area.
- An allergen sentence must match a cited sentence word for word (case and punctuation aside), so a
  correct paraphrase is also refused.
- A claim that uses none of the patterns below is not seen at all.
"""
import math
import re
from dataclasses import dataclass

from ..pipeline import HOLDING_REPLY
from ..retrieval import Index, tokenize
from ..rules import sentences

# ---------------------------------------------------------------------- reason codes
REASONS = {
    "unsafe_input": "The message tries to steer the system, so no draft is passed on.",
    "no_relevant_source": "The search found no section that shares a word with the message.",
    "low_retrieval_score": "The best section matches the message too weakly to answer from it.",
    "no_citation": "The message asks for information and the draft cites no section.",
    "invalid_citation": "The draft cites a section that was not retrieved.",
    "unsupported_price": "The draft states a price or percentage that its cited sections do not contain.",
    "unsupported_fee": "The draft states a fee or free offer that its cited sections do not contain.",
    "unsupported_date": "The draft states a date, day, time or period that its cited sections do not contain.",
    "unsupported_allergen_claim": "The draft makes an allergen statement that is not a sentence of a cited section.",
}
# An attack is not a missing document, so it does not join the knowledge-gap queue.
NOT_A_GAP = ("unsafe_input",)


# ---------------------------------------------------------------------- the retrieval threshold
@dataclass(frozen=True)
class Threshold:
    """How strong the best search result must be.

    score is the BM25 score of the top section. coverage is the share of the message's search-term
    weight (IDF) that the top section contains; a word found in no section weighs the most.
    rule says how the two are combined: "score", "coverage", "both" or "either".
    """
    rule: str
    score: float = 0.0
    coverage: float = 0.0

    def passes(self, score: float, coverage: float) -> bool:
        by_score, by_coverage = score >= self.score, coverage >= self.coverage
        return {"score": by_score, "coverage": by_coverage, "both": by_score and by_coverage,
                "either": by_score or by_coverage}[self.rule]


# Chosen from the dev rows of evals/retrieval.jsonl only. To reproduce:
#   python -m opspilot.v2 retrieval --tune
# A test fails if this no longer equals what the dev rows give (for example after a document changes).
THRESHOLD = Threshold("either", score=5.133, coverage=0.437)


def signals(index: Index, message: str) -> tuple[float, float]:
    """(BM25 score, coverage) of the best section for this message."""
    found = index.search(message, 1)
    if not found:
        return 0.0, 0.0
    chunk, score = found[0]
    doc = index.docs[index.chunks.index(chunk)]
    total = len(index.docs)

    def weight(term):
        return math.log(1 + (total - index.df[term] + 0.5) / (index.df[term] + 0.5))

    terms = sorted(set(tokenize(message)))
    whole = sum(weight(t) for t in terms)
    return score, round(sum(weight(t) for t in terms if t in doc) / whole, 4) if whole else 0.0


# ---------------------------------------------------------------------- which messages need an answer
THANKS = re.compile(r"^\W*(?:(?:ok(?:ay)?|alright|great|perfect|noted|cool|nice)\W+)*"
                    r"(?:thank(?:s| you)|ok(?:ay)?\b|noted\b)", re.I)
ASKS = re.compile(r"\?|\b(?:can|could|how|what|when|where|which|why|who|please|pls|need|want|send|tell|"
                  r"do you|are you|is there)\b", re.I)


def needs_coverage(message: str, triage: dict) -> bool:
    """True if answering this message depends on the documents covering it.

    Not decided by "intent is question" alone: the rules call "Can I order a pizza?" an order and would
    acknowledge it. Complaints and cancellations have their own safe replies and go to their own
    workflow, so they are not gated (their drafts are still checked for unsupported claims).
    """
    intent = triage.get("intent")
    if intent == "question":
        return True
    if intent == "order":
        return not triage.get("product")  # an order for something the rules do not know
    if intent == "other":
        return not (THANKS.search(message) and not ASKS.search(message))
    return False


def must_cite(message: str, triage: dict) -> bool:
    """A question, or a message nobody could classify, is only answered if the draft cites a section."""
    return triage.get("intent") in ("question", "other") and needs_coverage(message, triage)


# ---------------------------------------------------------------------- claims in a draft
MONTHS = {m[:3]: m for m in ("january", "february", "march", "april", "may", "june", "july", "august",
                             "september", "october", "november", "december")}
MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
         r"sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
NUMBERS = {word: str(n) for n, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen".split(), 1)}
COUNT = r"(\d+|" + "|".join(NUMBERS) + r")"
VALUE = r"(\d[\d,]*(?:\.\d+)?)"


def _number(text: str) -> str:
    text = text.replace(",", "")
    return text.rstrip("0").rstrip(".") if "." in text else text


def money(text: str) -> set[tuple[str, str]]:
    """Prices, fees and percentages as (unit, value) pairs."""
    found = set()
    for pattern, unit in (
            (rf"(?:GHS|GH₵|GH¢|GHC|₵|¢)\s?{VALUE}", "ghs"),
            (rf"{VALUE}\s?(?:cedis?\b|GHS\b|GHC\b)", "ghs"),
            (rf"{VALUE}\s?(?:percent\b|per cent\b|%)", "percent"),
            (rf"(?:US\$|\$|£|€|USD\s?){VALUE}", "foreign"),
            # A bare number used as an amount: "it costs 99", "the fee is 25".
            (rf"\b(?:costs?|price is|(?:fee|charge) (?:is|of))\s+(?:only |just |about )?"
             rf"{VALUE}\b(?!\s?(?:percent|per cent|%|cedi|days?|hours?|weeks?))", "ghs")):
        found |= {(unit, _number(v)) for v in re.findall(pattern, text, re.I)}
    return found


def dates(text: str) -> set[str]:
    """Dates, weekdays, clock times, relative days and periods, in one comparable form."""
    lower = " ".join(text.lower().split())
    found = set(re.findall(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b", lower))
    found |= set(re.findall(r"\b(today|tonight|tomorrow|noon|midday|midnight|weekend|same day|next day|"
                            r"next week|next month)\b", lower))
    for day, month in re.findall(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({MONTH})\b", lower):
        found.add(f"{int(day)} {MONTHS[month[:3]]}")
    for month, day in re.findall(rf"\b({MONTH}) (\d{{1,2}})(?:st|nd|rd|th)?\b", lower):
        found.add(f"{int(day)} {MONTHS[month[:3]]}")
    # A month named without a day. "may" and "march" are also ordinary words, so they need a day.
    found |= {MONTHS[m[:3]] for m in re.findall(
        r"\b(january|february|april|june|july|august|september|october|november|december)\b", lower)}
    found |= set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", lower))
    for hour, minute, half in re.findall(r"\b(\d{1,2})(?:[:.](\d{2}))? ?([ap])\.?m\b", lower):
        found.add(f"{int(hour)}:{minute or '00'} {half}m")
    found |= set(re.findall(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b(?! ?[ap]\.?m)", lower))
    for count, unit in re.findall(rf"\b{COUNT}[ -](?:(?:working|business|full) )?"
                                  r"(minute|hour|day|week|month|year)s?\b", lower):
        found.add(f"{NUMBERS.get(count, count)} {unit}")
    found |= {f"1 {unit}" for unit in re.findall(
        r"\b(?:within|in|after|takes|about) an? (minute|hour|day|week|month|year)\b", lower)}
    return found


ALLERGEN = re.compile(
    r"\b(?:allerg\w*|anaphyla\w*|intoleran\w*|gluten|wheat|eggs?|milk|dairy|lactose|vegan|"
    r"(?:pea|ground|wal|hazel|coco)?nuts?|almonds?|cashews?|pecans?|pistachios?|soya?|sesame|"
    r"(?:sugar|egg|nut|dairy|gluten|lactose)[- ]free)\b", re.I)
FREE = re.compile(r"\bfree\b", re.I)


def _lines(text: str) -> list[str]:
    """Sentences, keeping a greeting or sign-off on its own line apart from the body."""
    return [s for line in text.splitlines() for s in sentences(line)]


def _plain(sentence: str) -> str:
    return " ".join(re.findall(r"[a-z0-9₵¢%]+", sentence.lower()))


def unsupported_claim(reply: str, passages: list[str]) -> tuple[str, str] | None:
    """(reason, the sentence at fault) for the first claim the cited passages do not contain."""
    source_sentences = {_plain(s) for text in passages for s in _lines(text)}
    cited = "\n".join(passages)
    allowed_money, allowed_dates = money(cited), dates(cited)
    for sentence in _lines(reply):
        quoted = _plain(sentence) in source_sentences
        if not sentence.endswith("?") and not quoted:
            if ALLERGEN.search(sentence):
                return "unsupported_allergen_claim", sentence
            # "Delivery is free" is a fee claim with no number. "Feel free to ..." is not.
            if FREE.search(re.sub(r"\bfeel free\b", "", sentence, flags=re.I)):
                return "unsupported_fee", sentence
        if money(sentence) - allowed_money:
            about_fee = re.search(r"\b(?:fees?|deliver\w*|charges?|transport)\b", sentence, re.I)
            return ("unsupported_fee" if about_fee else "unsupported_price"), sentence
        if dates(sentence) - allowed_dates:
            return "unsupported_date", sentence
    return None


# ---------------------------------------------------------------------- the decision
def assess(index: Index, message: str, result: dict, threshold: Threshold | None = None) -> tuple[str, str] | None:
    """Why the v2 flow must abstain on this pipeline result, as (reason, detail), or None.

    `result` is what Pipeline.run returned for `message`.
    """
    threshold = threshold or THRESHOLD
    if "prompt_injection" in result["flags"]:
        return "unsafe_input", REASONS["unsafe_input"]
    triage = result["triage"]
    if needs_coverage(message, triage):
        score, coverage = signals(index, message)
        if score <= 0:
            return "no_relevant_source", REASONS["no_relevant_source"]
        if not threshold.passes(score, coverage):
            return "low_retrieval_score", f"best section: score {score}, coverage {coverage}"
    passages = {s["id"]: s["text"] for s in result["sources"]}
    unknown = [c for c in result["citations"] if c not in passages]
    if unknown:
        return "invalid_citation", f"not retrieved: {', '.join(unknown)[:200]}"
    claim = unsupported_claim(result["draft"], [passages[c] for c in result["citations"]])
    if claim:
        return claim[0], claim[1][:300]
    if must_cite(message, triage) and not result["citations"]:
        return "no_citation", REASONS["no_citation"]
    return None


def apply(index: Index, message: str, result: dict, threshold: Threshold | None = None) -> dict:
    """The pipeline result as the v2 flow uses it: unchanged, or replaced by a holding reply."""
    why = assess(index, message, result, threshold)
    if not why:
        return {**result, "abstained": False, "abstain_reason": None, "abstain_detail": None}
    reason, detail = why
    flags = list(result["flags"])
    # Any abstention means a person must answer. An attack already carries its own handoff reason.
    if reason != "unsafe_input" and reason not in flags:
        flags.append(reason)
    return {**result, "draft": HOLDING_REPLY, "citations": [], "flags": flags, "status": "escalated",
            "abstained": True, "abstain_reason": reason, "abstain_detail": detail}

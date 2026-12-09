"""Evidence: where in the source document each extracted value comes from.

An LLM can return a plausible value that is not in the document. This module answers, for every field,
"can that value be found in the text, and where?". It is deterministic and model-agnostic: it looks only
at the original text and the extracted data, so the same check applies to the rules engine and to Claude.

Statuses (the UI pairs each with an icon and a label, never colour alone):
  found      the value appears in the document (spans say where)
  supported  a judgement (intent, priority) backed by wording that appears in the document
  inferred   a judgement or derived value that is not literally in the document
  not_found  the AI returned a value that cannot be located in the document: possible hallucination
  missing    the AI returned nothing for this field
"""
from __future__ import annotations

import re
from typing import Any

from .llm import DATE_CANDIDATES, HIGH_WORDS, INTENT_KEYWORDS, LOW_WORDS, _parse_date

MAX_SPANS = 4
# A number is a standalone amount only if it is not glued into an identifier ("SCH-2026-0917") or a date
# ("2026-09-17"): no digit, dot, comma or hyphen before it, and nothing that continues it after it.
NUMBER = re.compile(r"(?<![\d.,-])\d(?:[\d.,]*\d)?(?!\w|[.,]\d|-\d)")
US_NUMBER = re.compile(r"^(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d+)?$")        # 1,234.50
EU_NUMBER = re.compile(r"^(?:\d{1,3}(?:\.\d{3})*|\d+)(?:,\d+)?$")         # 1.234,50
# When an amount appears on several lines, prefer the line that is labelled for that field.
LINE_HINTS = {
    "subtotal": re.compile(r"sub[\s-]?total", re.I),
    "tax": re.compile(r"\b(vat|tax|gst)\b", re.I),
    "total": re.compile(r"total|amount\s+due|balance\s+due", re.I),
}
NOT_THIS_LINE = {"total": re.compile(r"sub[\s-]?total", re.I)}
SYMBOLS = {"USD": r"\$", "EUR": "€", "GBP": "£"}

INVOICE_FIELDS = [("vendor", "Vendor"), ("invoice_number", "Invoice number"), ("issue_date", "Issue date"),
                  ("due_date", "Due date"), ("currency", "Currency"), ("subtotal", "Subtotal"),
                  ("tax", "Tax"), ("total", "Total")]
STATUSES = ("found", "supported", "inferred", "not_found", "missing")


# --------------------------------------------------------------------------- locating values
def _in_address(text: str, start: int, end: int) -> bool:
    """True if the span sits inside an email address (the whitespace-delimited word contains an @)."""
    a = start
    while a > 0 and not text[a - 1].isspace():
        a -= 1
    b = end
    while b < len(text) and not text[b].isspace():
        b += 1
    return "@" in text[a:b]


def find_text(text: str, value: str, strict: bool = False) -> list[tuple[int, int]]:
    """Occurrences of `value`, ignoring case. Loose matching also ignores spacing and punctuation
    ("FZ-LLC" = "FZ LLC"). Either way the match must be a whole token: "INV-1234" is not found inside
    "INV-1234-B", because an identifier that is only partly there is exactly what a model gets wrong.
    Strict matching is for names and also refuses matches inside an email address, so "Rania Khalil" is
    not "found" in rania.khalil@example.com: words may only be joined by spaces, hyphens, apostrophes and ampersands."""
    tokens = re.findall(r"[^\W_]+", value)       # letters and digits in any script
    if not tokens:
        return []
    joiner = r"[\s'’&-]+" if strict else r"[\W_]+"
    pattern = (r"(?<![^\W_])(?<![^\W_]-)" + joiner.join(map(re.escape, tokens))
               + r"(?![^\W_])(?!-[^\W_])")
    spans = [m.span() for m in re.finditer(pattern, text, re.I)]
    if strict:
        spans = [sp for sp in spans if not _in_address(text, *sp)]
    return spans[:MAX_SPANS]


def number_values(token: str) -> list[float]:
    """What a written number can mean. "1,200" is 1200 in US notation and 1.2 in European, so both count."""
    values = []
    if US_NUMBER.match(token):
        values.append(float(token.replace(",", "")))
    if EU_NUMBER.match(token):
        values.append(float(token.replace(".", "").replace(",", ".")))
    return values


def find_amount(text: str, value: float, field: str | None = None) -> list[tuple[int, int]]:
    hits = []
    for m in NUMBER.finditer(text):
        if any(abs(number - value) < 0.005 for number in number_values(m.group(0))):
            hits.append(m.span())
    hint = LINE_HINTS.get(field or "")
    if len(hits) > 1 and hint:
        skip = NOT_THIS_LINE.get(field or "")
        labelled = [h for h in hits if _line(text, h[0]) and hint.search(_line(text, h[0]))
                    and not (skip and skip.search(_line(text, h[0])))]
        hits = labelled or hits
    return hits[:MAX_SPANS]


# "5th October 2026", "5 of October 2026", "October 5th, 2026"
ORDINAL_DATE = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)\b(?: of)? [A-Za-z]{3,9}\.?,? \d{4}|\b[A-Za-z]{3,9}\.? \d{1,2}(?:st|nd|rd|th),? \d{4}")


def find_date(text: str, iso: str) -> list[tuple[int, int]]:
    spans = [m.span() for m in DATE_CANDIDATES.finditer(text) if _parse_date(m.group(0)) == iso]
    for m in ORDINAL_DATE.finditer(text):
        plain = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", m.group(0)).replace(" of ", " ")
        if _parse_date(plain) == iso:
            spans.append(m.span())
    return sorted(set(spans))[:MAX_SPANS]


def find_currency(text: str, code: str) -> list[tuple[int, int]]:
    pattern = rf"\b{re.escape(code)}\b" + (f"|{SYMBOLS[code]}" if code in SYMBOLS else "")
    return [m.span() for m in re.finditer(pattern, text, re.I)][:2]      # the first mentions are enough


def find_phrases(text: str, phrases: list[str]) -> list[tuple[int, int]]:
    spans = [m.span() for p in phrases for m in re.finditer(re.escape(p), text, re.I)]
    return sorted(set(spans))[:MAX_SPANS + 2]


def _line(text: str, index: int) -> str:
    start = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    return text[start:end if end >= 0 else len(text)]


# --------------------------------------------------------------------------- building the report
def _field(key: str, label: str, value: Any, status: str, spans: list[tuple[int, int]] | None = None,
           note: str | None = None) -> dict[str, Any]:
    return {"key": key, "label": label, "value": None if value is None else str(value), "status": status,
            "note": note, "spans": [list(s) for s in (spans or [])]}


def _located(key: str, label: str, value: Any, spans: list[tuple[int, int]]) -> dict[str, Any]:
    """A value that must be in the document: found, missing, or suspicious."""
    if value in (None, ""):
        return _field(key, label, None, "missing")
    if spans:
        return _field(key, label, value, "found", spans)
    return _field(key, label, value, "not_found", note="The AI returned this, but it does not appear in the document.")


def _derived(key: str, label: str, value: Any, spans: list[tuple[int, int]], why: str) -> dict[str, Any]:
    """A value that may legitimately be worked out rather than written (a name taken from an address)."""
    if value in (None, ""):
        return _field(key, label, None, "missing")
    if spans:
        return _field(key, label, value, "found", spans)
    return _field(key, label, value, "inferred", note=why)


def _are(labels: list[str]) -> str:
    """'Total is' / 'Subtotal, Tax and Total are'"""
    if len(labels) == 1:
        return f"{labels[0]} is"
    return f"{', '.join(labels[:-1])} and {labels[-1]} are"


def _invoice(text: str, inv: dict) -> tuple[list[dict], list[dict]]:
    fields = []
    for key, label in INVOICE_FIELDS:
        value = inv.get(key)
        if value in (None, ""):
            spans: list[tuple[int, int]] = []
        elif key in ("issue_date", "due_date"):
            spans = find_date(text, str(value))
        elif key == "currency":
            spans = find_currency(text, str(value))
        elif key in ("subtotal", "tax", "total"):
            try:
                spans = find_amount(text, float(value), key)
            except (TypeError, ValueError):
                spans = []
        else:
            spans = find_text(text, str(value))
        if key == "currency":
            fields.append(_derived(key, label, value, spans,
                                   "The document uses a symbol or abbreviation, not the currency code."))
        else:
            fields.append(_located(key, label, value, spans))
    checks = []
    sub, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")
    invented = [f["label"] for f in fields if f["key"] in ("subtotal", "tax", "total") and f["status"] == "not_found"]
    if invented and sub is not None and tax is not None and total is not None:
        # 0 + 50 = 50 is true arithmetic on numbers the AI made up; a tick there would be false reassurance.
        checks.append({"name": "Totals not checked", "ok": False,
                       "note": f"{_are(invented)} not in the document, so adding the amounts up proves nothing"})
    elif sub is not None and tax is not None and total is not None:
        ok = abs(sub + tax - total) <= 0.01
        checks.append({"name": "Totals add up" if ok else "Totals don't add up", "ok": ok,
                       "note": f"{sub:,.2f} + {tax:,.2f} = {sub + tax:,.2f}" + ("" if ok else f", but the total is {total:,.2f}")})
    return fields, checks


def _email(text: str, cls: dict) -> list[dict]:
    fields = []
    intent, priority = cls.get("intent"), cls.get("priority")

    phrases = find_phrases(text, INTENT_KEYWORDS.get(intent or "", []))
    if phrases:
        fields.append(_field("intent", "Intent", intent, "supported", phrases, "Wording in the email that points to this."))
    else:
        fields.append(_field("intent", "Intent", intent, "inferred", note="No telltale wording; the AI judged it from context."))

    if priority == "high":
        urgent = find_phrases(text, HIGH_WORDS)
        if urgent:
            fields.append(_field("priority", "Priority", priority, "supported", urgent, "Urgent wording in the email."))
        elif intent == "complaint":
            fields.append(_field("priority", "Priority", priority, "inferred", note="Complaints are treated as high priority."))
        else:
            fields.append(_field("priority", "Priority", priority, "inferred", note="No urgent wording; the AI judged it from context."))
    elif priority == "low":
        quiet = find_phrases(text, LOW_WORDS)
        fields.append(_field("priority", "Priority", priority, "supported" if quiet else "inferred", quiet,
                             "Low-urgency wording in the email." if quiet else "The AI judged it from context."))
    else:
        fields.append(_field("priority", "Priority", priority, "inferred", note="No urgency wording found, so it stays normal."))

    summary = cls.get("summary")
    spans = find_text(text, summary) if summary else []
    fields.append(_field("summary", "Summary", summary, "found" if spans else "inferred", spans,
                         None if spans else "Written by the AI, so it is not a quote."))

    name = cls.get("sender_name")
    fields.append(_derived("sender_name", "Sender", name, find_text(text, name, strict=True) if name else [],
                           "Worked out from the email address, not written in the message."))

    email = cls.get("sender_email")
    spans = [m.span() for m in re.finditer(re.escape(email), text, re.I)][:MAX_SPANS] if email else []
    fields.append(_located("sender_email", "Email address", email, spans))

    company = cls.get("company")
    fields.append(_derived("company", "Company", company, find_text(text, company, strict=True) if company else [],
                           "Worked out from the email domain, not written in the message."))
    return fields


def _utf16_offsets(text: str) -> list[int] | None:
    """The browser indexes strings in UTF-16 units, Python in code points. Only text with characters
    outside the basic plane (emoji) needs converting."""
    if all(ord(c) <= 0xFFFF for c in text):
        return None
    offsets = [0]
    for ch in text:
        offsets.append(offsets[-1] + (2 if ord(ch) > 0xFFFF else 1))
    return offsets


def build_evidence(text: str, data: dict) -> dict[str, Any] | None:
    """Evidence report for one run, or None if nothing was extracted yet."""
    inv, cls = data.get("invoice"), data.get("classification")
    if inv:
        kind, (fields, checks) = "invoice", _invoice(text, inv)
    elif cls:
        kind, fields, checks = "email", _email(text, cls), []
    else:
        return None
    offsets = _utf16_offsets(text)
    if offsets:
        for f in fields:
            f["spans"] = [[offsets[a], offsets[b]] for a, b in f["spans"]]
    counts = {s: sum(f["status"] == s for f in fields) for s in STATUSES}
    return {"kind": kind, "fields": fields, "counts": counts, "checks": checks}

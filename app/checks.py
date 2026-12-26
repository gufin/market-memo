"""Checks in plain code. Each problem has a reason that the agent can act on."""
import re
import unicodedata
from datetime import date

from app.config import MIN_COMPS, TARGET_CURRENCY, TARGET_UNIT, WINDOW_MONTHS

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def issue(code: str, where: str, reason: str) -> dict:
    return {"code": code, "where": where, "reason": reason}


# ---------- 1. Check the research ----------

def long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def months_before(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    for day in range(d.day, 0, -1):  # 31 March minus one month -> last day of February
        try:
            return date(y, m + 1, day)
        except ValueError:
            continue
    raise ValueError("unreachable")


# The demo feeds quote prices in one format. Keep all three fields together
# so a day, year or a second quote cannot supply part of a price.
QUOTE = re.compile(r"\b(USD|AED|EUR|GBP)\s+((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s+per\s+(sq ft|sq m)\b")
CLOSED = re.compile(r"\b(?:was sold|changed hands|closed|confirms the sale)\b", re.I)


def check_research(comps: list[dict], conversions: dict[str, dict], sources: dict[str, dict], as_of: str) -> list[dict]:
    problems = []
    oldest = months_before(date.fromisoformat(as_of), WINDOW_MONTHS)
    seen: dict[tuple, str] = {}

    for c in comps:
        sid = c["source_id"]
        src = sources.get(sid)
        if not src:
            problems.append(issue("unknown_source", sid, f"{sid} is not in the source list. Remove it."))
            continue

        # Does the source really say this?
        text = src["text"]
        quotes = {(cur, float(amount.replace(",", "")), unit) for cur, amount, unit in QUOTE.findall(text)}
        if (c["currency"], float(c["price"]), c["unit"]) not in quotes:
            problems.append(issue("price_not_in_source", sid,
                f"{sid} does not quote {c['currency']} {c['price']} per {c['unit']}. Copy the full price as printed."))
        if not any(cur == c["currency"] for cur, _, _ in quotes):
            problems.append(issue("currency_not_in_source", sid, f"The currency {c['currency']} is not printed in {sid}. Read it again."))
        if not any(unit == c["unit"] for _, _, unit in quotes):
            problems.append(issue("unit_not_in_source", sid, f"The unit '{c['unit']}' is not printed in {sid}. Read it again."))
        try:
            deal_date = date.fromisoformat(c["deal_date"])
            date_ok = bool(re.search(r"\b" + long_date(c["deal_date"]) + r"\b", text))
        except ValueError:
            deal_date, date_ok = None, False
        if not date_ok:
            problems.append(issue("date_not_in_source", sid, f"The deal date {c['deal_date']} is not printed in {sid}. Read it again."))

        # Is it a valid comparable?
        if c["asset_type"] != "office" or not re.search(r"\boffice\b", text, re.I):
            problems.append(issue("not_office", sid, f"Cannot confirm an office deal in {sid}. Remove it."))
            continue
        if c["deal_status"] != "closed" or not CLOSED.search(text):
            problems.append(issue("not_closed", sid, f"{sid} is not a closed sale. Remove it."))
            continue
        if deal_date and not oldest <= deal_date <= date.fromisoformat(as_of):
            problems.append(issue("stale_deal", sid,
                f"{sid} closed on {c['deal_date']}. Only deals from {oldest} to {as_of} count. Remove it."))
            continue
        # Each local document covers one building, named in the title.
        building = src.get("title", c["property"]).split(":", 1)[0].strip().casefold()
        if not building or building != c["property"].strip().casefold():
            problems.append(issue("property_mismatch", sid, f"Copy the building name from the title of {sid}."))
        key = (building, deal_date.isoformat() if deal_date else c["deal_date"])
        if key in seen:
            problems.append(issue("duplicate_deal", sid, f"{sid} reports the same deal as {seen[key]}. Keep {seen[key]} and remove {sid}."))
            continue
        seen[key] = sid

        # Can it be compared with the others?
        if (c["currency"], c["unit"]) != (TARGET_CURRENCY, TARGET_UNIT):
            conv = conversions.get(c.get("conversion_id") or "")
            if not conv:
                problems.append(issue("needs_conversion", sid,
                    f"{sid} is in {c['currency']} per {c['unit']}. The calculation needs {TARGET_CURRENCY} per {TARGET_UNIT}. "
                    f"Call convert_price for {sid}, then submit it again with the conversion_id. Do not remove the deal."))
            elif (conv["source_id"], conv["amount"], conv["currency"], conv["unit"]) != (sid, float(c["price"]), c["currency"], c["unit"]):
                problems.append(issue("wrong_conversion", sid, f"{conv['id']} was made from other figures. Convert {sid} again."))
        elif c.get("conversion_id"):
            problems.append(issue("wrong_conversion", sid, f"{sid} is already in {TARGET_CURRENCY} per {TARGET_UNIT}. Remove the conversion_id."))
    return problems


def enough_evidence(comps: list[dict]) -> bool:
    return len(comps) >= MIN_COMPS


# ---------- 2. Check the memo ----------

CITE = re.compile(r"\[([A-Z0-9]+(?:-[A-Z0-9]+)*(?:\s*,\s*[A-Z0-9]+(?:-[A-Z0-9]+)*)*)\]")
MONTH = "|".join(MONTHS)
DATE = re.compile(rf"(?:(\d{{1,2}})\s+)?({MONTH})\s+(?:(\d{{1,2}}),\s+)?(\d{{4}})")
NUMBER = re.compile(r"(?:(USD|AED|EUR|GBP|US\$|\$|€|£)\s?)?(\d[\d,]*(?:\.\d+)?)(\s?%)?")
SYMBOLS = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP"}
REQUIRED = ["CALC-COUNT", "CALC-AVG", "CALC-LOW", "CALC-HIGH"]


def plain(text: str) -> str:
    """Models like special spaces and hyphens. Turn them into normal ones, and 2026-08-14 into 14 August 2026."""
    text = re.sub("[\u2010-\u2012]", "-", unicodedata.normalize("NFKC", text))

    def named(m: re.Match) -> str:
        try:
            return long_date(m[0])
        except ValueError:
            return m[0]  # not a real date: the number check will report it
    return re.sub(r"\b\d{4}-\d{2}-\d{2}\b", named, text)


def sentences(memo: str) -> list[str]:
    # "USD 410. [S-1]" -> "USD 410 [S-1]." so that a citation stays with its sentence.
    memo = re.sub(r"([.!?])((?:\s*\[[^\]]+\])+)", r"\2\1", memo)
    parts = []
    for line in memo.splitlines():
        line = line.strip(" #*-|\t")
        parts += [p for p in re.split(r"(?<=[.!?])\s+", line) if p]
    return parts


def same_number(printed: str, value: float) -> bool:
    """412 and 411.6 both match 411.6. 400 does not."""
    decimals = len(printed.split(".")[1]) if "." in printed else 0
    number = float(printed.replace(",", ""))
    return abs(number - value) <= 0.5 * 10 ** -decimals + 1e-9


def check_memo(memo: str, facts: dict[str, dict]) -> list[dict]:
    problems = []
    if not memo.strip():
        return [issue("empty_memo", "memo", "The memo is empty.")]
    names = sorted((f["label"].removesuffix(" sale") for f in facts.values()), key=len, reverse=True)
    used: set[str] = set()

    for s in sentences(plain(memo)):
        cites = [c.strip() for group in CITE.findall(s) for c in group.split(",")]
        short = s if len(s) < 90 else s[:87] + "..."
        for c in cites:
            if c not in facts:
                problems.append(issue("unknown_citation", short, f"[{c}] does not exist. Use only IDs from the facts table."))
        cited = [facts[c] for c in cites if c in facts]

        text = CITE.sub("", s)
        for name in names:
            text = text.replace(name, "")

        dates = list(DATE.finditer(text))
        numbers = list(NUMBER.finditer(DATE.sub(" ", text)))
        if (dates or numbers) and not cites:
            problems.append(issue("no_source", short, "This sentence has a figure or a date but no source ID in brackets."))
            continue
        if not cited:
            continue

        for m in dates:
            day, month, year = m[1] or m[3], MONTHS.index(m[2]) + 1, int(m[4])
            known = [date.fromisoformat(f["date"]) for f in cited if f.get("date")]
            if not any((d.year, d.month) == (year, month) and (not day or d.day == int(day)) for d in known):
                problems.append(issue("wrong_date", short, f"'{m[0].strip()}' does not match the date of the cited source."))

        for m in numbers:
            currency = SYMBOLS.get(m[1], m[1])
            matches = [(i, v) for i, f in zip([c for c in cites if c in facts], cited)
                       for v in f["values"] if same_number(m[2], v["value"])]
            if m[3] or not matches:
                problems.append(issue("number_mismatch", short, f"{m[0].strip()} does not match any figure in {', '.join(cites)}."))
                continue
            if currency:
                matches = [(i, v) for i, v in matches if v["currency"] == currency]
                if not matches:
                    problems.append(issue("wrong_currency", short, f"{m[0].strip()} has the wrong currency."))
                    continue
            elif all(v["currency"] for _, v in matches):
                problems.append(issue("no_currency", short, f"{m[2]} is a price, but it has no currency."))
            used.update(i for i, _ in matches)
        if any(v["currency"] == "USD" for f in cited for v in f["values"]) and re.search(r"USD|\$", text) \
                and not re.search(r"per (sq ft|square foot)|/\s?sq ft|psf", text):
            problems.append(issue("no_unit", short, "This price has no area unit. Write 'per sq ft'."))

    for r in REQUIRED:
        if r not in used:
            problems.append(issue("missing_figure", "memo", f"The memo does not state {facts[r]['label'].lower()} [{r}]."))
    return problems

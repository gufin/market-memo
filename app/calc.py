"""All arithmetic. The model never calculates anything."""
from statistics import mean, median

from app.sources import fx

SQFT_PER_SQM = 10.7639


def to_usd_per_sqft(amount: float, currency: str, unit: str) -> float:
    rate = fx()["usd_per_unit"][currency]
    usd = amount * rate
    if unit == "sq m":
        usd /= SQFT_PER_SQM
    elif unit != "sq ft":
        raise ValueError(f"Unknown area unit: {unit}")
    return round(usd, 2)


def convert_price(source_id: str, amount: float, currency: str, unit: str) -> dict:
    """The record is kept, so a reviewer can see how each figure was converted."""
    return {
        "id": f"CONV-{source_id}",
        "source_id": source_id,
        "amount": amount,
        "currency": currency,
        "unit": unit,
        "usd_per_sqft": to_usd_per_sqft(amount, currency, unit),
        "fx_rate": fx()["usd_per_unit"][currency],
        "sqft_per_unit": SQFT_PER_SQM if unit == "sq m" else 1,
        "fx_note": fx()["note"],
    }


def build_facts(comps: list[dict], conversions: dict[str, dict], as_of: str, window_months: int) -> dict[str, dict]:
    """Every number the memo may use, each with an ID that the memo must cite."""
    facts: dict[str, dict] = {}
    prices = []
    for c in comps:
        conv = conversions.get(c.get("conversion_id") or "")
        price = conv["usd_per_sqft"] if conv else round(float(c["price"]), 2)
        prices.append(price)
        facts[c["source_id"]] = {
            "label": f"{c['property']} sale",
            "values": [{"value": price, "currency": "USD"}],
            "date": c["deal_date"],
            "note": c.get("note", ""),
        }
        if conv:
            facts[c["source_id"]]["values"].append({"value": conv["amount"], "currency": conv["currency"]})

    def money(label: str, value: float, formula: str) -> dict:
        return {"label": label, "values": [{"value": round(value, 2), "currency": "USD"}], "formula": formula}

    n = len(prices)
    facts["CALC-COUNT"] = {"label": "Number of comparable deals", "values": [{"value": n, "currency": None}],
                           "formula": "count of accepted deals"}
    facts["CALC-AVG"] = money("Average price per sq ft", mean(prices), f"sum of {n} prices / {n}")
    facts["CALC-MEDIAN"] = money("Median price per sq ft", median(prices), f"middle of {n} sorted prices")
    facts["CALC-LOW"] = money("Lowest price per sq ft", min(prices), "minimum")
    facts["CALC-HIGH"] = money("Highest price per sq ft", max(prices), "maximum")
    facts["SCOPE"] = {"label": "Deal window in months and data date",
                      "values": [{"value": window_months, "currency": None}], "date": as_of}
    return facts

import pytest

from app.calc import build_facts, convert_price, to_usd_per_sqft
from app.checks import check_memo, check_research

SOURCES = {
    "S-1": {"text": "Alpha House, an office building, was sold on 14 August 2026 at USD 412 per sq ft."},
    "S-2": {"text": "Beta House, an office building, was sold on 3 June 2026 at AED 17,150 per sq m."},
    "S-3": {"text": "Gamma House, an office building, was sold on 9 March 2024 at USD 298 per sq ft."},
    "S-4": {"text": "The office building Alpha House was sold on 14 August 2026 at USD 412 per sq ft, a second report says."},
}
AS_OF = "2026-12-15"


def comp(sid="S-1", prop="Alpha House", price=412, currency="USD", unit="sq ft", day="2026-08-14", **kw):
    return {"source_id": sid, "property": prop, "price": price, "currency": currency, "unit": unit,
            "deal_date": day, "asset_type": "office", "deal_status": "closed", "conversion_id": None, **kw}


def codes(problems):
    return [p["code"] for p in problems]


def research(comps, conversions=None):
    return codes(check_research(comps, conversions or {}, SOURCES, AS_OF))


# --- arithmetic, compared with figures worked out by hand ---

def test_conversion():
    # 17,150 * 0.2723 = 4,669.945 USD per sq m; / 10.7639 = 433.85 USD per sq ft
    assert to_usd_per_sqft(17150, "AED", "sq m") == 433.85
    assert to_usd_per_sqft(100, "GBP", "sq ft") == 130.0


def test_unknown_unit():
    with pytest.raises(ValueError):
        to_usd_per_sqft(100, "USD", "acre")


# --- research checks ---

def test_good_deal_passes():
    assert research([comp()]) == []


@pytest.mark.parametrize("bad, code", [
    (comp(sid="S-9"), "unknown_source"),
    (comp(price=421), "price_not_in_source"),
    (comp(price=2026), "price_not_in_source"),
    (comp(price=14), "price_not_in_source"),
    (comp(currency="EUR"), "currency_not_in_source"),
    (comp(day="2026-08-15"), "date_not_in_source"),
    (comp(day="2026-08-04"), "date_not_in_source"),
    (comp(day="August"), "date_not_in_source"),
    (comp(asset_type="retail"), "not_office"),
    (comp(deal_status="asking"), "not_closed"),
    (comp("S-3", "Gamma House", 298, day="2024-03-09"), "stale_deal"),
    (comp("S-2", "Beta House", 17150, "AED", "sq m", "2026-06-03"), "needs_conversion"),
])
def test_bad_deal_is_caught(bad, code):
    assert code in research([bad])


def test_aed_price_labelled_as_usd_is_caught():
    found = research([comp("S-2", "Beta House", 17150, "USD", "sq ft", "2026-06-03")])
    assert "currency_not_in_source" in found and "unit_not_in_source" in found


def test_price_must_come_from_one_quote():
    sources = {"S-1": {"text": SOURCES["S-1"]["text"] + " Equivalent to AED 16,286.50 per sq m."}}
    problems = check_research([comp(price=16286.50)], {}, sources, AS_OF)
    assert codes(problems) == ["price_not_in_source"]


def test_source_must_support_the_model_classification():
    sources = {"S-1": {"title": "Other House: note", "text": "A shop listed on 14 August 2026 at USD 412 per sq ft."}}
    assert "not_office" in codes(check_research([comp()], {}, sources, AS_OF))
    sources["S-1"]["text"] = "An office listed on 14 August 2026 at USD 412 per sq ft."
    assert "not_closed" in codes(check_research([comp()], {}, sources, AS_OF))
    sources["S-1"]["text"] = SOURCES["S-1"]["text"]
    assert "property_mismatch" in codes(check_research([comp()], {}, sources, AS_OF))


def test_duplicate_is_caught():
    assert research([comp(), comp("S-4")]) == ["duplicate_deal"]


def test_conversion_must_match_the_deal():
    c = comp("S-2", "Beta House", 17150, "AED", "sq m", "2026-06-03", conversion_id="CONV-S-2")
    assert research([c], {"CONV-S-2": convert_price("S-2", 17150, "AED", "sq m")}) == []
    assert research([c], {"CONV-S-2": convert_price("S-2", 17150, "AED", "sq ft")}) == ["wrong_conversion"]


# --- memo checks ---

@pytest.fixture
def facts():
    comps = [comp(), comp("S-2", "Beta House", 17150, "AED", "sq m", "2026-06-03", conversion_id="CONV-S-2"),
             comp("S-5", "Delta House", 380, day="2026-05-01")]
    return build_facts(comps, {"CONV-S-2": convert_price("S-2", 17150, "AED", "sq m")}, AS_OF, 12)


GOOD = """# Office memo
We found 3 comparable deals [CALC-COUNT]. The average price is USD 409 per sq ft [CALC-AVG].
Prices run from USD 380 per sq ft [CALC-LOW] to USD 434 per sq ft [CALC-HIGH].
Alpha House sold for USD 412 per sq ft on 14 August 2026. [S-1]
"""


def test_facts(facts):
    # (412 + 433.85 + 380) / 3 = 408.62
    assert facts["CALC-AVG"]["values"][0]["value"] == 408.62
    assert facts["CALC-MEDIAN"]["values"][0]["value"] == 412


def test_good_memo_passes(facts):
    assert check_memo(GOOD, facts) == []


@pytest.mark.parametrize("old, new, code", [
    (" [CALC-AVG]", "", "no_source"),
    ("USD 409", "USD 400", "number_mismatch"),
    ("USD 409", "AED 409", "wrong_currency"),
    ("USD 409", "409", "no_currency"),
    ("USD 409 per sq ft", "USD 409", "no_unit"),
    ("14 August 2026", "14 July 2026", "wrong_date"),
    ("[S-1]", "[S-8]", "unknown_citation"),
    ("The average price is USD 409 per sq ft [CALC-AVG].", "", "missing_figure"),
    ("The average price is", "Prices grew 5% [CALC-AVG]. The average price is", "number_mismatch"),
])
def test_bad_memo_is_caught(facts, old, new, code):
    assert old in GOOD
    assert code in codes(check_memo(GOOD.replace(old, new), facts))


def test_other_ways_to_write_the_same_thing_pass(facts):
    # Real models wrote these. The first version of the check rejected them by mistake.
    assert check_memo(GOOD.replace("14 August 2026", "2026-08-14"), facts) == []
    assert check_memo(GOOD.replace("USD 412", "USD\u202f412").replace("14 August 2026", "2026\u201108\u201114"), facts) == []
    assert "wrong_date" in codes(check_memo(GOOD.replace("14 August 2026", "2026-08-15"), facts))
    assert "number_mismatch" in codes(check_memo(GOOD.replace("14 August 2026", "2026-13-45"), facts))


def test_empty_memo(facts):
    assert codes(check_memo("  ", facts)) == ["empty_memo"]

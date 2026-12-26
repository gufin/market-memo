"""The whole workflow with a scripted model. No network, no key."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app import graph, llm
from app.sources import source_map
from evals.run import missing_cases, passes, score, summarize

DEALS = {
    "PM-01": ("Harbour Exchange", 412, "USD", "sq ft", "2026-08-14"),
    "PM-02": ("Lantern Court", 386, "USD", "sq ft", "2026-06-03"),
    "PM-03": ("Al Noor House", 17150, "AED", "sq m", "2026-09-22"),
    "PM-04": ("Signal Tower", 298, "USD", "sq ft", "2024-03-09"),
    "PM-05": ("Cobalt Yard", 455, "USD", "sq ft", "2026-10-30"),
    "PM-06": ("Mercer Gate", 401, "USD", "sq ft", "2026-04-17"),
}
GOOD = ("We found 5 deals [CALC-COUNT]. The average is USD 417.57 per sq ft [CALC-AVG]. "
        "Prices run from USD 386 per sq ft [CALC-LOW] to USD 455 per sq ft [CALC-HIGH].")
BAD = "The average is about USD 400 per sq ft."


def deal(sid, conversion_id=None):
    prop, price, currency, unit, day = DEALS[sid]
    return dict(source_id=sid, property=prop, price=price, currency=currency, unit=unit, deal_date=day,
                asset_type="office", deal_status="closed", note="", conversion_id=conversion_id)


def call(name, **args):
    return NS(content="", tool_calls=[NS(id=f"c-{name}", function=NS(name=name, arguments=json.dumps(args)))])


def say(text):
    return NS(content=text, tool_calls=None)


PLAN = say('{"market": "Port Meridian", "focus": "Price level", "question": null}')
FIRST = call("submit_deals", deals=[deal(i) for i in DEALS])
CONVERT = call("convert_price", source_id="PM-03", amount=17150, currency="AED", unit="sq m")
FIXED = call("submit_deals", deals=[deal("PM-01"), deal("PM-02"), deal("PM-03", "CONV-PM-03"), deal("PM-05"), deal("PM-06")])


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.setattr(graph, "OUTBOX", tmp_path)
    workflow = graph.build(InMemorySaver())
    config = {"configurable": {"thread_id": "t"}, "recursion_limit": 60}
    replies, seen = [], []

    def fake_chat(name, messages, tools=None):
        seen.append((name, [dict(m) for m in messages]))
        return replies.pop(0)

    monkeypatch.setattr(llm, "chat", fake_chat)

    def go(graph_input, *script):
        replies.extend(script)
        if isinstance(graph_input, str):
            graph_input = {"run_id": "t", "brief": graph_input, "writer_version": "v1", "log": []}
        out = workflow.invoke(graph_input, config)
        assert not replies, "the workflow stopped too early"
        return out
    go.seen, go.outbox = seen, tmp_path
    return go


def test_case_a_trap_is_caught_and_fixed(run):
    s = run("memo", PLAN, FIRST, CONVERT, FIXED, say(GOOD))
    caught = [p["code"] for e in s["log"] for p in e["problems"]]
    assert caught == ["needs_conversion", "stale_deal"]
    assert s["status"] == "waiting_for_approval"
    assert s["facts"]["CALC-AVG"]["values"][0]["value"] == 417.57
    assert not list(run.outbox.iterdir()), "nothing leaves before approval"


@pytest.fixture
def web(monkeypatch, tmp_path):
    from app import config

    monkeypatch.setattr(config, "STATE", tmp_path)
    monkeypatch.setattr(graph, "OUTBOX", tmp_path)
    from app import web
    return web


def test_pages_load_together(web):
    """Two consultants with open pages used to hit one database connection at the same moment."""
    ids = ["one", "two"]
    for i in ids:
        web.sql("INSERT OR REPLACE INTO runs (id, brief, busy) VALUES (?, ?, 0)", (i, f"brief {i}"))
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda n: web.sql("SELECT brief FROM runs WHERE id = ?", (ids[n % 2],))[0], range(2000)))
    assert found == [[(f"brief {ids[n % 2]}",)] for n in range(2000)]


def test_review_page_handoff(web, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(web.pool, "submit", lambda fn, *args: fn(*args))
    revised = "# Port Meridian buyer briefing\n\n" + GOOD
    replies = iter([PLAN, FIRST, CONVERT, FIXED, say(GOOD), say(revised)])
    monkeypatch.setattr(llm, "chat", lambda *args: next(replies))
    client = TestClient(web.app)
    page = client.post("/runs", data={"brief": "Port Meridian office sales"})
    assert "Average of 5 sales" in page.text and "12 months to 2026-12-15" in page.text
    assert 'href="#PM-03">433.85</a>' in page.text
    assert "17,150 × 0.2723 ÷ 10.7639" in page.text
    path = page.url.path
    seen = re.search(r'name="seen" value="([^"]+)"', page.text)[1]
    comment = "Title it Port Meridian buyer briefing."
    client.post(path + "/decision", data={"action": "reject", "seen": seen, "comment": comment})

    reviewer = TestClient(web.app)
    assert path in reviewer.get("/").text
    updated = reviewer.get(path)
    assert comment in updated.text and "<h1>Port Meridian buyer briefing</h1>" in updated.text
    assert reviewer.post(path + "/decision", data={"action": "approve", "seen": seen}).status_code == 409
    assert not list(tmp_path.glob("*.md"))
    current = re.search(r'name="seen" value="([^"]+)"', updated.text)[1]
    delivered = reviewer.post(path + "/decision", data={"action": "approve", "seen": current})
    assert "Delivery (simulated)" in delivered.text
    assert next(tmp_path.glob("*.md")).read_text() == revised


def test_agent_gets_the_reason(run):
    run("memo", PLAN, FIRST, CONVERT, FIXED, say(GOOD))
    feedback = run.seen[2][1][-1]["content"]
    assert "PM-03 is in AED per sq m" in feedback and "PM-04 closed on 2024-03-09" in feedback


def test_approve_delivers(run):
    run("memo", PLAN, CONVERT, FIXED, say(GOOD))
    s = run(Command(resume={"approved": True, "comment": ""}))
    assert s["status"] == "delivered"
    assert (run.outbox / "t.md").read_text() == GOOD


def test_reject_sends_the_comment_to_the_writer(run):
    run("memo", PLAN, CONVERT, FIXED, say(GOOD))
    s = run(Command(resume={"approved": False, "comment": "Make it shorter"}), say(GOOD))
    assert "Make it shorter" in run.seen[-1][1][-1]["content"]
    assert s["status"] == "waiting_for_approval"
    assert not list(run.outbox.iterdir())


def test_bad_memo_is_blocked_after_retries(run):
    s = run("memo", PLAN, CONVERT, FIXED, say(BAD), say(BAD), say(BAD))
    assert s["status"] == "blocked"
    assert s["first_draft_problems"]


def test_first_draft_score_survives_a_retry(run):
    s = run("memo", PLAN, CONVERT, FIXED, say(BAD), say(GOOD))
    assert s["status"] == "waiting_for_approval"
    assert s["first_draft_problems"], "the evaluation must still see the bad first draft"


def test_too_few_deals_means_no_memo(run):
    s = run("memo", PLAN, call("submit_deals", deals=[deal("PM-01"), deal("PM-02")]))
    assert s["status"] == "insufficient_evidence" and not s["memo"]


def test_unknown_market_asks_a_question(run):
    s = run("memo", say('{"market": null, "question": "Which market?"}'))
    assert s["status"] == "needs_clarification" and s["message"] == "Which market?"


def test_bad_tool_arguments_go_back_to_the_agent(run):
    s = run("memo", PLAN, call("submit_deals", deals=[{"source_id": "PM-01"}]), CONVERT, FIXED, say(GOOD))
    assert s["status"] == "waiting_for_approval"


def test_model_gets_one_more_try_when_it_runs_out_of_tokens(monkeypatch):
    answers = [NS(choices=[NS(finish_reason="length", message=say(""))]), NS(choices=[NS(finish_reason="stop", message=say("ok"))])]
    fake = NS(chat=NS(completions=NS(create=lambda **_: answers.pop(0))))
    monkeypatch.setattr(llm, "client", lambda: fake)
    assert llm.chat("writer", []).content == "ok"


# --- golden set and gate ---

def test_golden_set_is_consistent():
    from app.config import DATA
    cases = json.loads((DATA / "golden/cases.json").read_text())
    assert len(cases) == 16 and len({c["id"] for c in cases}) == 16
    for c in cases:
        if c["expected"]["source_ids"]:
            market = c["input"]["brief"].split(" in ")[1].rstrip(".")
            assert set(c["expected"]["source_ids"]) <= set(source_map(market))


def test_gate():
    expected = {"status": "waiting_for_approval", "source_ids": ["A"], "average": 100.0}
    good = {"status": "waiting_for_approval", "source_ids": ["A"], "average": 100.0, "first_draft_problems": []}
    bad = good | {"first_draft_problems": [{"code": "no_source"}]}
    assert passes(summarize([score(expected, good)] * 10))
    assert not passes(summarize([score(expected, good)] * 8 + [score(expected, bad)] * 2))


def test_unchanged_cases_are_not_written_again():
    cases = [{"id": "a", "input": {"brief": "x"}, "expected": {"average": 1.0}}, {"id": "b", "input": {}, "expected": {}}]
    items = [NS(id="a", input={"brief": "x"}, expected_output={"average": 1.0})]
    assert [c["id"] for c in missing_cases(cases, items)] == ["b"]
    assert missing_cases(cases, items + [NS(id="b", input={}, expected_output={})]) == []

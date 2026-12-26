"""The workflow. Agents propose, code checks, a person approves.

planner -> researcher -> check_research -> calculate -> writer -> check_memo -> human_review -> deliver
               ^______________|                           ^___________|              |
                 problems found                           |  problems found          |
                                                          |__________________________|
                                                             rejected with a comment
"""
import operator
from datetime import datetime, timezone
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app import agents, calc, checks
from app.config import MAX_RETRIES, MIN_COMPS, OUTBOX, WINDOW_MONTHS
from app.sources import find_market, source_map
from app.tracing import step


class State(TypedDict, total=False):
    run_id: str
    brief: str
    writer_version: str
    status: str
    message: str
    market: str
    focus: str
    # research
    messages: list[dict]
    deals: list[dict]
    conversions: dict[str, dict]
    research_problems: list[dict]
    research_tries: int
    # memo
    facts: dict[str, dict]
    memo: str
    memo_problems: list[dict]
    memo_tries: int
    first_draft_problems: list[dict]
    comment: str
    # history for the page
    log: Annotated[list[dict], operator.add]


def entry(name: str, ok: bool, text: str, problems: list[dict] | None = None) -> list[dict]:
    return [{"step": name, "ok": ok, "text": text, "problems": problems or [],
             "at": datetime.now(timezone.utc).strftime("%H:%M:%S")}]


def planner(s: State):
    with step("planner", "agent", s["brief"]) as span:
        p = agents.plan(s["brief"])
        span.update(output=p)
    market = find_market(p["market"])
    if not market:
        question = p["question"] or "Which market do you need?"
        return {"status": "needs_clarification", "message": question, "log": entry("Planner", False, question)}
    return {"status": "running", "market": market["name"], "focus": p["focus"], "messages": [], "conversions": {},
            "research_problems": [], "research_tries": 0, "memo": "", "memo_problems": [], "memo_tries": 0, "comment": "",
            "log": entry("Planner", True, f"Market: {market['name']}. {p['focus']}")}


def researcher(s: State):
    with step("researcher", "agent", {"market": s["market"], "problems": s["research_problems"]}) as span:
        deals, messages, conversions = agents.research(
            s["market"], s["focus"], s["messages"], s["conversions"], s["research_problems"])
        span.update(output=deals)
    return {"deals": deals, "messages": messages, "conversions": conversions, "research_tries": s["research_tries"] + 1,
            "log": entry("Researcher", True, f"Submitted {len(deals)} deals: {', '.join(d['source_id'] for d in deals)}")}


def check_research(s: State):
    market = find_market(s["market"])
    with step("check: research", "guardrail", s["deals"]) as span:
        problems = checks.check_research(s["deals"], s["conversions"], source_map(s["market"]), market["as_of"])
        span.update(output=problems or "passed", level="WARNING" if problems else "DEFAULT")
    out = {"research_problems": problems}
    if problems:
        out["log"] = entry("Check in code: deals", False, f"{len(problems)} problem(s) found", problems)
        if s["research_tries"] > MAX_RETRIES:
            out |= {"status": "blocked", "message": "The deals still fail the checks. A person must look at the sources."}
    elif not checks.enough_evidence(s["deals"]):
        text = f"Only {len(s['deals'])} valid deal(s). A memo needs at least {MIN_COMPS}. No memo was written."
        out |= {"status": "insufficient_evidence", "message": text, "log": entry("Check in code: deals", False, text)}
    else:
        out["log"] = entry("Check in code: deals", True, "All deals passed")
    return out


def after_research(s: State):
    if s["status"] != "running":
        return END
    return "researcher" if s["research_problems"] else "calculate"


def calculate(s: State):
    as_of = find_market(s["market"])["as_of"]
    with step("calculate", "tool", s["deals"]) as span:
        facts = calc.build_facts(s["deals"], s["conversions"], as_of, WINDOW_MONTHS)
        span.update(output=facts)
    average = facts["CALC-AVG"]["values"][0]["value"]
    return {"facts": facts, "log": entry("Calculation in code", True, f"Average USD {average} per sq ft from {len(s['deals'])} deals")}


def writer(s: State):
    with step("writer", "agent", {"problems": s["memo_problems"], "comment": s["comment"]}) as span:
        memo = agents.write(s["market"], s["focus"], s["facts"], s["writer_version"], s["memo"], s["memo_problems"], s["comment"])
        span.update(output=memo)
    return {"memo": memo, "memo_tries": s["memo_tries"] + 1, "log": entry("Writer", True, f"Draft written (prompt {s['writer_version']})")}


def check_memo(s: State):
    with step("check: memo", "guardrail", s["memo"]) as span:
        problems = checks.check_memo(s["memo"], s["facts"])
        span.update(output=problems or "passed", level="WARNING" if problems else "DEFAULT")
    out = {"memo_problems": problems}
    if "first_draft_problems" not in s:
        out["first_draft_problems"] = problems  # the evaluation scores the first draft
    if not problems:
        return out | {"status": "waiting_for_approval", "log": entry("Check in code: memo", True, "Every figure has a source and matches the calculation")}
    out["log"] = entry("Check in code: memo", False, f"{len(problems)} problem(s) found", problems)
    if s["memo_tries"] > MAX_RETRIES:
        out |= {"status": "blocked", "message": "The memo still fails the checks. It cannot be approved."}
    return out


def after_memo(s: State):
    if s["status"] == "blocked":
        return END
    return "writer" if s["memo_problems"] else "human_review"


def human_review(s: State):
    decision = interrupt({"memo": s["memo"]})  # the graph stops here and waits for a person
    if decision["approved"]:
        return {"status": "approved", "log": entry("Consultant", True, "Approved")}
    return {"status": "running", "comment": decision["comment"], "memo_tries": 0,
            "log": entry("Consultant", False, f"Rejected: {decision['comment']}")}


def deliver(s: State):
    """Sending is simulated: the approved memo is saved to a folder."""
    OUTBOX.mkdir(exist_ok=True)
    (OUTBOX / f"{s['run_id']}.md").write_text(s["memo"])
    return {"status": "delivered", "log": entry("Delivery (simulated)", True, f"Saved to outbox/{s['run_id']}.md")}


def build(checkpointer):
    g = StateGraph(State)
    for node in (planner, researcher, check_research, calculate, writer, check_memo, human_review, deliver):
        g.add_node(node.__name__, node)
    g.add_edge(START, "planner")
    g.add_conditional_edges("planner", lambda s: "researcher" if s["status"] == "running" else END, ["researcher", END])
    g.add_edge("researcher", "check_research")
    g.add_conditional_edges("check_research", after_research, ["researcher", "calculate", END])
    g.add_edge("calculate", "writer")
    g.add_edge("writer", "check_memo")
    g.add_conditional_edges("check_memo", after_memo, ["writer", "human_review", END])
    g.add_conditional_edges("human_review", lambda s: "deliver" if s["status"] == "approved" else "writer", ["deliver", "writer"])
    g.add_edge("deliver", END)
    return g.compile(checkpointer=checkpointer)

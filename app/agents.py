"""The three agents: planner, researcher, writer. They choose and write. They do not calculate."""
import json
from typing import Literal

from pydantic import BaseModel, ValidationError

from app import llm
from app.calc import convert_price
from app.checks import long_date
from app.config import MAX_RESEARCH_STEPS, PROMPTS
from app.sources import fx, markets, source_map
from app.tracing import step


def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text()


# ---------- planner ----------

class Plan(BaseModel):
    market: str | None = None
    focus: str = ""
    question: str | None = None


def plan(brief: str) -> dict:
    system = prompt("planner").replace("{markets}", ", ".join(markets()))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": brief}]
    reply = llm.text_of(llm.chat("planner", messages))
    try:
        return Plan(**llm.parse_json(reply)).model_dump()
    except (ValidationError, json.JSONDecodeError):
        return Plan(question="I could not read the request. Which market do you need?").model_dump()


# ---------- researcher ----------

class Deal(BaseModel):
    source_id: str
    property: str
    price: float
    currency: Literal["USD", "AED", "EUR", "GBP"]
    unit: Literal["sq ft", "sq m"]
    deal_date: str
    asset_type: Literal["office", "retail", "industrial", "residential", "other"]
    deal_status: Literal["closed", "asking", "offer"]
    note: str = ""
    conversion_id: str | None = None


def tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


STR, NUM = {"type": "string"}, {"type": "number"}
UNIT = {"type": "string", "enum": ["sq ft", "sq m"]}
CURRENCY = {"type": "string", "enum": ["USD", "AED", "EUR", "GBP"]}
TOOLS = [
    tool("list_sources", "List the source documents for this market.", {}, []),
    tool("read_sources", "Read the full text of source documents.",
         {"source_ids": {"type": "array", "items": STR}}, ["source_ids"]),
    tool("convert_price", "Convert one printed price to USD per sq ft. Code does the calculation and returns a conversion_id.",
         {"source_id": STR, "amount": NUM, "currency": CURRENCY, "unit": UNIT}, ["source_id", "amount", "currency", "unit"]),
    tool("submit_deals", "Submit the full list of deals.", {"deals": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "source_id": STR, "property": STR, "price": {**NUM, "description": "as printed in the source"},
            "currency": CURRENCY, "unit": UNIT, "deal_date": {**STR, "description": "YYYY-MM-DD"},
            "asset_type": {"type": "string", "enum": ["office", "retail", "industrial", "residential", "other"]},
            "deal_status": {"type": "string", "enum": ["closed", "asking", "offer"]},
            "note": STR, "conversion_id": {"type": ["string", "null"]},
        },
        "required": ["source_id", "property", "price", "currency", "unit", "deal_date", "asset_type", "deal_status", "note"],
    }}}, ["deals"]),
]


def run_tool(name: str, args: dict, market: str, conversions: dict) -> dict | list:
    sources = source_map(market)
    if name == "list_sources":
        return [{"id": s["id"], "title": s["title"], "publisher": s["publisher"]} for s in sources.values()]
    if name == "read_sources":
        return {i: sources[i]["text"] if i in sources else "No such source." for i in args["source_ids"]}
    if name == "convert_price":
        if args["source_id"] not in sources or args["currency"] not in fx()["usd_per_unit"]:
            return {"error": "Unknown source or currency."}
        conv = convert_price(args["source_id"], float(args["amount"]), args["currency"], args["unit"])
        conversions[conv["id"]] = conv
        return {"conversion_id": conv["id"], "usd_per_sqft": conv["usd_per_sqft"]}
    return {"error": f"Unknown tool {name}."}


def research(market: str, focus: str, messages: list[dict], conversions: dict, problems: list[dict]):
    """A tool-calling loop. Returns (deals, messages, conversions)."""
    messages, conversions = list(messages), dict(conversions)
    if not messages:
        messages = [{"role": "system", "content": prompt("researcher")},
                    {"role": "user", "content": f"Market: {market}. Focus: {focus}"}]
    if problems:
        reasons = "\n".join(f"- {p['reason']}" for p in problems)
        messages.append({"role": "user", "content": f"The check found problems:\n{reasons}\nFix them and submit the full list again."})

    for _ in range(MAX_RESEARCH_STEPS):
        reply = llm.chat("researcher", messages, TOOLS)
        calls = reply.tool_calls or []
        messages.append({"role": "assistant", "content": reply.content or "", **({"tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
            for c in calls]} if calls else {})})
        if not calls:
            messages.append({"role": "user", "content": "Use the tools. Finish with submit_deals."})
            continue

        submitted = None
        for c in calls:
            name = c.function.name
            with step(f"tool: {name}", "tool", c.function.arguments) as span:
                try:
                    args = json.loads(c.function.arguments or "{}")
                    if name == "submit_deals":
                        submitted = [Deal(**d).model_dump() for d in args["deals"]]
                        result = {"received": len(submitted)}
                    else:
                        result = run_tool(name, args, market, conversions)
                except (ValidationError, ValueError, KeyError, TypeError) as e:
                    result = {"error": f"Bad arguments: {e}"[:600]}
                span.update(output=result)
            messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result)})
        if submitted is not None:
            return submitted, messages, conversions
    return [], messages, conversions


# ---------- writer ----------

def facts_table(facts: dict[str, dict]) -> str:
    rows = []
    for fact_id, f in facts.items():
        first = f["values"][0]  # the writer sees only the final figure, not the raw one
        value = f"{first['value']:g}" if first["currency"] is None else f"{first['currency']} {first['value']:.2f} per sq ft"
        rows.append(f"{fact_id} | {f['label']} | {value}" + (f" | date {long_date(f['date'])}" if f.get("date") else "")
                    + (f" | {f['note']}" if f.get("note") else ""))
    return "\n".join(rows)


def write(market: str, focus: str, facts: dict, version: str, draft: str, problems: list[dict], comment: str) -> str:
    messages = [{"role": "system", "content": prompt(f"writer_{version}")},
                {"role": "user", "content": f"Market: {market}\nThe memo must answer: {focus}\n\nFacts:\n{facts_table(facts)}"}]
    if draft and (problems or comment):
        feedback = "\n".join(f"- {p['reason']} In: \"{p['where']}\"" for p in problems)
        if comment:
            feedback += f"\n- Comment from the consultant: {comment}"
        messages += [{"role": "assistant", "content": draft},
                     {"role": "user", "content": f"Fix these problems and return the full memo only:\n{feedback}"}]
    return llm.text_of(llm.chat(f"writer {version}", messages))

"""Runs the golden set as a Langfuse experiment and decides if a writer prompt may be released.

python -m evals.run v1        score a version
python -m evals.run v3 --release   make it active, only if it passes three runs in a row
"""
import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone

from langfuse import Evaluation, get_client
from langgraph.checkpoint.memory import InMemorySaver

from app import graph
from app.config import DATA, MODEL, PROMPTS, RESULTS

DATASET = "market-memo-golden"
THRESHOLD = 0.9  # each score must reach this
RELEASE_RUNS = 3  # models vary: a weak prompt can pass once by luck
SCORES = {
    "outcome": "ended in the right state",
    "deals": "used exactly the right deals",
    "average": "average price is right",
    "first_draft": "first memo draft passed all checks",
}


def score(expected: dict, output: dict) -> dict[str, bool | None]:
    """None means that the score does not apply to this case."""
    has_memo = expected["status"] == "waiting_for_approval"
    average = output["average"]
    return {
        "outcome": output["status"] == expected["status"],
        "deals": sorted(output["source_ids"]) == expected["source_ids"] if expected["source_ids"] else None,
        "average": average is not None and abs(average - expected["average"]) <= 0.05 if has_memo else None,
        # First draft only. Retries can hide a bad prompt.
        "first_draft": output["first_draft_problems"] == [] if has_memo else None,
    }


def summarize(rows: list[dict]) -> dict[str, float]:
    """rows: the scores of each case."""
    means = {}
    for name in SCORES:
        values = [r[name] for r in rows if r.get(name) is not None]
        means[name] = sum(values) / len(values) if values else 0.0
    return means


def passes(means: dict[str, float]) -> bool:
    return all(v >= THRESHOLD for v in means.values())


def make_task(version: str):
    workflow = graph.build(InMemorySaver())

    def run_case(item):
        run_id = uuid.uuid4().hex[:10]
        s = workflow.invoke({"run_id": run_id, "brief": item.input["brief"], "writer_version": version, "log": []},
                            {"configurable": {"thread_id": run_id}, "recursion_limit": 60})
        facts = s.get("facts") or {}
        return {"status": s["status"], "source_ids": [d["source_id"] for d in s.get("deals", [])],
                "average": facts["CALC-AVG"]["values"][0]["value"] if facts else None,
                "first_draft_problems": s.get("first_draft_problems"), "memo": s.get("memo")}

    async def task(*, item, **_):
        # The workflow is blocking code. Without a thread, the cases would run one by one.
        return await asyncio.to_thread(run_case, item)
    return task


def evaluate(*, output, expected_output, **_):
    return [Evaluation(name=n, value=float(v)) for n, v in score(expected_output, output).items() if v is not None]


def missing_cases(cases: list[dict], items) -> list[dict]:
    """Cases that are not in Langfuse yet, or that changed."""
    known = {i.id: (i.input, i.expected_output) for i in items}
    return [c for c in cases if known.get(c["id"]) != (c["input"], c["expected"])]


def sync_dataset(langfuse, cases: list[dict]):
    """Writes only what is new. Rewriting on every run creates duplicates when two runs start together."""
    langfuse.create_dataset(name=DATASET, description="Fictional markets with a known right answer")
    dataset = langfuse.get_dataset(DATASET)
    for c in missing_cases(cases, dataset.items):
        langfuse.create_dataset_item(dataset_name=DATASET, id=c["id"], input=c["input"], expected_output=c["expected"])
    dataset = langfuse.get_dataset(DATASET)
    if sorted(i.id for i in dataset.items) != sorted(c["id"] for c in cases):
        sys.exit("The dataset in Langfuse does not match data/golden/cases.json. Wait a minute and run again.")
    return dataset


def run_once(langfuse, dataset, cases: list[dict], version: str) -> bool:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    run_id = uuid.uuid4().hex[:4]
    print(f"Writer prompt {version}, {len(cases)} cases, model {MODEL}\n", flush=True)
    result = dataset.run_experiment(
        name=f"writer {version}", run_name=f"writer {version} - {stamp} - {run_id}", task=make_task(version),
        evaluators=[evaluate], max_concurrency=8, metadata={"writer_version": version, "model": MODEL})
    langfuse.flush()

    rows = []
    for r in result.item_results:
        output = r.output or {}
        scores = {e.name: bool(e.value) for e in r.evaluations}
        rows.append({"case": r.item.id, "scores": scores, "status": output.get("status"),
                     "first_draft_problems": output.get("first_draft_problems") or []})
    # A case that crashed has no result. Count it as failed.
    done = {r["case"] for r in rows}
    rows += [{"case": c["id"], "scores": dict.fromkeys(SCORES, False), "status": "crashed", "first_draft_problems": []}
             for c in cases if c["id"] not in done]

    for r in sorted(rows, key=lambda r: r["case"]):
        failed = [n for n, ok in r["scores"].items() if not ok]
        codes = sorted({p["code"] for p in r["first_draft_problems"]})
        detail = f"  ({', '.join(codes)})" if codes else ""
        print(f"  {'FAIL' if failed else 'ok  '}  {r['case']:<14} {', '.join(failed)}{detail}")
    means = summarize([r["scores"] for r in rows])
    print()
    for name, value in means.items():
        print(f"  {value:>4.0%}  {SCORES[name]}{'' if value >= THRESHOLD else f'   <-- below {THRESHOLD:.0%}'}")

    ok = passes(means)
    RESULTS.mkdir(exist_ok=True)
    file = RESULTS / f"{stamp.replace(':', '').replace(' ', '_')}_{version}_{run_id}.json"
    file.write_text(json.dumps({"version": version, "model": MODEL, "at": stamp, "passed": ok, "scores": means, "cases": rows}, indent=2))
    return ok


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("version", choices=sorted(p.stem.removeprefix("writer_") for p in PROMPTS.glob("writer_v*.md")))
    parser.add_argument("--release", action="store_true")
    args = parser.parse_args()

    langfuse = get_client()
    if not langfuse.auth_check():
        sys.exit("Langfuse is not ready.")
    cases = json.loads((DATA / "golden/cases.json").read_text())
    dataset = sync_dataset(langfuse, cases)
    active = PROMPTS / "writer_active.txt"

    runs = RELEASE_RUNS if args.release else 1
    for n in range(1, runs + 1):
        if runs > 1:
            print(f"--- Run {n} of {runs} ---")
        if not run_once(langfuse, dataset, cases, args.version):
            print(f"\nREJECTED. Active writer prompt: {active.read_text().strip()}")
            sys.exit(1)
        print()
    if args.release:
        active.write_text(args.version + "\n")
        print("RELEASED.", end=" ")
    else:
        print("PASSED.", end=" ")
    print(f"Active writer prompt: {active.read_text().strip()}")


if __name__ == "__main__":
    main()

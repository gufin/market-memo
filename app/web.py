"""The review page. Local only: it has no login."""
import hashlib
import html
import re
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import markdown
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from app import graph
from app.calc import SQFT_PER_SQM
from app.checks import CITE
from app.config import LANGFUSE_UI_URL, MODEL, NEBIUS_API_KEY, PROMPTS, STATE
from app.sources import source_map
from app.tracing import memo_trace, trace_id

STATE.mkdir(exist_ok=True)
db = sqlite3.connect(STATE / "runs.db", check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, brief TEXT, error TEXT, busy INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP)")
db.execute("UPDATE runs SET busy = 0, error = 'The app restarted during this step.' WHERE busy = 1")
db.commit()
db_lock = Lock()
workflow = graph.build(SqliteSaver(sqlite3.connect(STATE / "graph.db", check_same_thread=False)))
pool = ThreadPoolExecutor(max_workers=2)

app = FastAPI(title="Market memo")
templates = Jinja2Templates(directory="app/templates")


def sql(query: str, args: tuple = ()) -> tuple[list, int]:
    """Requests run in threads and share one connection, so only one may use it at a time."""
    with db_lock:
        cursor = db.execute(query, args)
        rows = cursor.fetchall()
        db.commit()
        return rows, cursor.rowcount


def active_version() -> str:
    return (PROMPTS / "writer_active.txt").read_text().strip()


def config(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}, "recursion_limit": 60}


def memo_hash(memo: str) -> str:
    return hashlib.sha256(memo.encode()).hexdigest()[:16]


def execute(run_id: str, name: str, graph_input) -> None:
    """Runs in a background thread until the graph ends or waits for a person."""
    error = None
    try:
        shown = graph_input.resume if isinstance(graph_input, Command) else graph_input["brief"]
        with memo_trace(run_id, name, shown, ["demo"]) as span:
            result = workflow.invoke(graph_input, config(run_id))
            span.update(output={"status": result["status"], "memo": result.get("memo")})
    except Exception as e:
        error = f"{type(e).__name__}: {e}"[:500]
    sql("UPDATE runs SET busy = 0, error = ? WHERE id = ?", (error, run_id))


def memo_html(memo: str) -> str:
    """The memo comes from a model, so escape it before it becomes HTML."""
    page = markdown.markdown(html.escape(memo, quote=False))

    def links(m: re.Match) -> str:
        return "".join(f'<a class="cite" href="#{i.strip()}">{i.strip()}</a>' for i in m[1].split(","))
    return CITE.sub(links, page)


@app.get("/")
def home(request: Request):
    rows, _ = sql("SELECT id, brief, error, busy, created FROM runs ORDER BY created DESC LIMIT 20")
    runs = [{"id": r[0], "brief": r[1], "created": r[4],
             "status": "running" if r[3] else "error" if r[2] else workflow.get_state(config(r[0])).values.get("status", "")} for r in rows]
    return templates.TemplateResponse(request, "home.html", {
        "runs": runs, "ready": bool(NEBIUS_API_KEY and MODEL), "model": MODEL, "version": active_version()})


@app.post("/runs")
def start(brief: str = Form(min_length=3, max_length=1000)):
    run_id = uuid.uuid4().hex[:10]
    sql("INSERT INTO runs (id, brief, busy) VALUES (?, ?, 1)", (run_id, brief))
    pool.submit(execute, run_id, "write memo", {"run_id": run_id, "brief": brief, "writer_version": active_version(), "log": []})
    return RedirectResponse(f"/runs/{run_id}", status_code=303)


@app.get("/runs/{run_id}")
def show(request: Request, run_id: str):
    rows, _ = sql("SELECT brief, error, busy FROM runs WHERE id = ?", (run_id,))
    if not rows:
        raise HTTPException(404)
    row = rows[0]
    s = workflow.get_state(config(run_id)).values
    return templates.TemplateResponse(request, "run.html", {
        "id": run_id, "brief": row[0], "error": row[1], "busy": bool(row[2]), "s": s,
        "status": "running" if row[2] else "error" if row[1] else s.get("status", ""),
        "memo": memo_html(s.get("memo") or ""), "memo_hash": memo_hash(s.get("memo") or ""),
        "sources": source_map(s["market"]) if s.get("market") else {},
        "conversions": {d["source_id"]: s["conversions"][d["conversion_id"]]
                        for d in s.get("deals", []) if s.get("facts") and d.get("conversion_id")},
        "sqft_per_sqm": SQFT_PER_SQM,
        "used": {d["source_id"] for d in s.get("deals", [])},
        "trace_url": f"{LANGFUSE_UI_URL}/traces/{trace_id(run_id)}"})


@app.post("/runs/{run_id}/decision")
def decide(run_id: str, action: str = Form(), seen: str = Form(), comment: str = Form("")):
    s = workflow.get_state(config(run_id)).values
    if s.get("status") != "waiting_for_approval":
        raise HTTPException(409, "This memo is not waiting for approval.")
    if seen != memo_hash(s["memo"]):
        raise HTTPException(409, "The memo changed after you opened the page. Reload it.")
    if action not in ("approve", "reject"):
        raise HTTPException(422, "Unknown action.")
    if action == "reject" and not comment.strip():
        raise HTTPException(422, "Write a comment, so the writer knows what to change.")
    # Only one click can win, even if two arrive together.
    _, changed = sql("UPDATE runs SET busy = 1 WHERE id = ? AND busy = 0", (run_id,))
    if changed != 1:
        raise HTTPException(409, "A decision is already in progress.")
    pool.submit(execute, run_id, f"consultant: {action}",
                Command(resume={"approved": action == "approve", "comment": comment.strip()}))
    return RedirectResponse(f"/runs/{run_id}", status_code=303)

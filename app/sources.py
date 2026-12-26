"""Local, fictional source documents. Stands in for a real data pipeline."""
import json
from functools import lru_cache

from app.config import DATA


@lru_cache
def markets() -> dict[str, dict]:
    """All markets by name: {name, as_of, sources: [{id, title, publisher, text}]}."""
    files = [*sorted((DATA / "demo").glob("*.json")), *sorted((DATA / "golden/markets").glob("*.json"))]
    loaded = [json.loads(f.read_text()) for f in files]
    return {m["name"]: m for m in loaded}


def find_market(name: str | None) -> dict | None:
    wanted = (name or "").strip().lower()
    return next((m for n, m in markets().items() if n.lower() == wanted), None)


def source_map(market: str) -> dict[str, dict]:
    found = find_market(market)
    return {s["id"]: s for s in found["sources"]} if found else {}


@lru_cache
def fx() -> dict:
    return json.loads((DATA / "fx.json").read_text())

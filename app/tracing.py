"""Langfuse helpers. One memo = one trace, even when it waits for a person in the middle."""
from contextlib import contextmanager

from langfuse import get_client, propagate_attributes


def trace_id(run_id: str) -> str:
    return get_client().create_trace_id(seed=run_id)


@contextmanager
def step(name: str, kind: str = "span", input=None):
    with get_client().start_as_current_observation(name=name, as_type=kind, input=input) as span:
        yield span


@contextmanager
def memo_trace(run_id: str, name: str, input, tags: list[str]):
    context = {"trace_id": trace_id(run_id)}
    with get_client().start_as_current_observation(name=name, as_type="agent", input=input, trace_context=context) as span:
        with propagate_attributes(trace_name="market-memo", session_id=run_id, tags=tags):
            yield span
    get_client().flush()

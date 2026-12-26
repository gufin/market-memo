"""Tests must not write traces to Langfuse."""
import os

os.environ["LANGFUSE_TRACING_ENABLED"] = "false"

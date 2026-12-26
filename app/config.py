"""Settings and business rules. The rules live in code, not in a prompt."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PROMPTS = ROOT / "prompts"
OUTBOX = ROOT / "outbox"
STATE = ROOT / "state"
RESULTS = ROOT / "results"

NEBIUS_API_KEY = os.getenv("NEBIUS_API_KEY", "")
NEBIUS_BASE_URL = os.getenv("NEBIUS_BASE_URL", "https://api.tokenfactory.nebius.com/v1/")
MODEL = os.getenv("MODEL", "")
# With the default effort, GLM-5.4 sometimes spent its whole token limit on thinking and returned nothing.
REASONING_EFFORT = os.getenv("REASONING_EFFORT", "medium")
LANGFUSE_UI_URL = os.getenv("LANGFUSE_UI_URL", "http://localhost:3000/project/market-memo")

# What counts as a valid comparable deal.
TARGET_CURRENCY = "USD"
TARGET_UNIT = "sq ft"
WINDOW_MONTHS = 12
MIN_COMPS = 3

# How many times a check may send work back to an agent.
MAX_RETRIES = 2
# How many model calls the researcher may make in one attempt.
MAX_RESEARCH_STEPS = 12

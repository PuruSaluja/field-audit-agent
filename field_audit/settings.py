"""Project-wide settings: every folder location and the model name, defined once and imported everywhere."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent      # the project folder
load_dotenv(ROOT / ".env")                          # API keys and MODEL

MODEL = os.getenv("MODEL", "claude-sonnet-5-5")

PROMPTS_DIR = ROOT / "field_audit" / "agent" / "prompts"   # system.md, analyze.md, finalize.md
TENANTS_DIR = ROOT / "config" / "tenants"                  # one standards.yaml per brand
FIXTURES_DIR = ROOT / "fixtures"                           # sample notes + saved Google reviews (demo data)
LOGS_DIR = ROOT / "logs"                                   # per-run audit logs (created at run time)
CACHE_DIR = ROOT / "cache"                                 # per-location reviews cache (created at run time)

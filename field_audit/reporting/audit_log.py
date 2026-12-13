"""Per-run JSON audit log: logs/{tenant_id}/{location_id}/{run_id}.json (rewritten as the run progresses)."""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from field_audit.core.schemas import AuditRun
from field_audit.settings import LOGS_DIR


def new_run_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"


def log_path(run: AuditRun) -> Path:
    return LOGS_DIR / run.tenant_id / run.location_id / f"{run.run_id}.json"


def write_run(run: AuditRun) -> Path:
    path = log_path(run)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(run.model_dump(mode="json"), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path

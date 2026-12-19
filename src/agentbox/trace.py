"""Trace Recorder: records every step and writes trace.json.

Phase 1: numbered steps, a final status, optional top-level metadata, and an
atomic write. Phase 5 adds richer observability (timestamps, run metadata).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class TraceRecorder:
    def __init__(self) -> None:
        self.status: str | None = None
        self.steps: list[dict[str, Any]] = []
        self.metadata: dict[str, Any] = {}

    def add(self, step_type: str, **fields: Any) -> dict[str, Any]:
        step = {"step": len(self.steps) + 1, "type": step_type, **fields}
        self.steps.append(step)
        return step

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "steps": self.steps, **self.metadata}

    def write(self, path: Path) -> None:
        """Write via a temp file + rename, so a crash never leaves half a trace."""
        path = Path(path)
        fd, tmp = tempfile.mkstemp(dir=path.parent or ".", prefix=".trace-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.to_dict(), fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

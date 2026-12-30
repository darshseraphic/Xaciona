"""Append-only progress evidence for a single disposable migration attempt."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path


class MigrationJournal:
    def __init__(self, path: Path):
        # An interrupted attempt is never resumed implicitly against a partial target.
        self.path = path
        self._stream = path.open("x", encoding="utf-8")
        self.stage = None
        self.record("attempt_started")

    def record(self, event, **fields):
        row = {"time_utc": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        self._stream.write(json.dumps(row, sort_keys=True) + "\n")
        self._stream.flush()
        os.fsync(self._stream.fileno())

    def enter(self, stage):
        if not isinstance(stage, str) or not stage.replace("_", "").isalnum():
            raise ValueError("Invalid migration stage")
        if self.stage:
            self.record("stage_completed", stage=self.stage)
        self.stage = stage
        self.record("stage_started", stage=stage)

    def finish(self, *, error_type=None):
        try:
            if error_type:
                self.record("attempt_blocked", stage=self.stage, error_type=error_type,
                            recovery="investigate_and_use_fresh_verified_target")
            else:
                if self.stage:
                    self.record("stage_completed", stage=self.stage)
                self.record("attempt_completed")
        finally:
            self._stream.close()

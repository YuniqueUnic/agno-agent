"""File-backed Photon event-stream cursor store for restart-safe resumption."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


class FileCursorStore:
    """Persist the latest handled Photon event sequence atomically on disk."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._last_seq = 0

    @property
    def path(self) -> Path:
        return self._path

    async def load(self) -> int:
        async with self._lock:
            seq = await asyncio.to_thread(self._read_sync)
            self._last_seq = seq
            return seq

    async def save(self, seq: int) -> None:
        if seq < 0:
            raise ValueError(f"Cursor sequence must be non-negative, got {seq}")
        async with self._lock:
            if seq < self._last_seq:
                return
            await asyncio.to_thread(self._write_sync, seq)
            self._last_seq = seq

    def _read_sync(self) -> int:
        if not self._path.exists():
            return 0
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read cursor file %s (%s); starting from 0", self._path, exc)
            return 0

        seq = payload.get("seq") if isinstance(payload, dict) else None
        if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
            return seq
        logger.warning("Invalid cursor payload in %s; starting from 0", self._path)
        return 0

    def _write_sync(self, seq: int) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps({"seq": seq}) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._path.parent),
            prefix=f".{self._path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

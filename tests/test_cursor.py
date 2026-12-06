"""Unit tests for atomic file-backed Photon cursor storage."""

from __future__ import annotations

from pathlib import Path

import pytest

from agno_agent.cursor import FileCursorStore


async def test_load_returns_zero_when_missing(tmp_path: Path) -> None:
    store = FileCursorStore(tmp_path / "photon-cursor.json")
    assert await store.load() == 0


async def test_save_and_reload_persists_cursor_atomically(tmp_path: Path) -> None:
    cursor_path = tmp_path / "nested" / "photon-cursor.json"
    store = FileCursorStore(cursor_path)

    await store.save(42)
    assert await store.load() == 42

    fresh = FileCursorStore(cursor_path)
    assert await fresh.load() == 42
    assert [p.name for p in cursor_path.parent.iterdir()] == ["photon-cursor.json"]


async def test_save_ignores_regressing_sequence(tmp_path: Path) -> None:
    cursor_path = tmp_path / "photon-cursor.json"
    store = FileCursorStore(cursor_path)

    await store.save(100)
    await store.save(50)
    assert await FileCursorStore(cursor_path).load() == 100


async def test_save_rejects_negative_sequence(tmp_path: Path) -> None:
    store = FileCursorStore(tmp_path / "photon-cursor.json")
    with pytest.raises(ValueError, match="non-negative"):
        await store.save(-1)


@pytest.mark.parametrize("bad_content", ["{not-json", '{"seq": "42"}', '{"seq": true}', "[]"])
async def test_load_recovers_from_corrupt_cursor_file(tmp_path: Path, bad_content: str) -> None:
    cursor_path = tmp_path / "photon-cursor.json"
    cursor_path.write_text(bad_content, encoding="utf-8")
    store = FileCursorStore(cursor_path)
    assert await store.load() == 0

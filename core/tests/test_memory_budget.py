from __future__ import annotations

from agentcore import memory


def test_long_turn_is_trimmed_on_save(tmp_path):
    root = str(tmp_path)
    memory.save_exchange("secretary", 1, "x" * 50000, "y" * 50000, root=root)
    loaded = memory.load("secretary", 1, root=root)
    assert sum(len(m["content"]) for m in loaded) < 3000


def test_load_respects_total_budget(tmp_path):
    root = str(tmp_path)
    for i in range(16):
        memory.save_exchange("secretary", 2, f"turno {i} " + "a" * 1000, "b" * 1000, root=root)
    loaded = memory.load("secretary", 2, root=root)
    total = sum(len(m["content"]) for m in loaded)
    assert total <= memory.MAX_TOTAL_CHARS + 400
    # The most recent turn must survive the budget cut.
    assert "turno 15" in loaded[-2]["content"]


def test_old_history_is_trimmed_when_loaded(tmp_path):
    root = str(tmp_path)
    path = memory._path("secretary", 3, root)
    import json
    path.write_text(
        json.dumps({"ts": "2026-10-01", "user": {"role": "user", "content": "z" * 20000},
                    "assistant": {"role": "assistant", "content": "w" * 20000}}) + "\n",
        encoding="utf-8",
    )
    loaded = memory.load("secretary", 3, root=root)
    assert sum(len(m["content"]) for m in loaded) < 3000

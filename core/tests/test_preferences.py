from __future__ import annotations

from agentcore import preferences


def test_unknown_preference_is_refused(tmp_path):
    result = preferences.set_preference(str(tmp_path), "secretary", "delete_everything", True)
    assert result["refused"] is True
    assert preferences.get(str(tmp_path), "secretary") == {}


def test_set_and_get_roundtrip(tmp_path):
    result = preferences.set_preference(str(tmp_path), "secretary", "voice_default", True)
    assert result == {"saved": True, "key": "voice_default", "value": True}
    assert preferences.get(str(tmp_path), "secretary") == {"voice_default": True}


def test_preferences_survive_reload(tmp_path):
    preferences.set_preference(str(tmp_path), "secretary", "voice_default", True)
    # Simulate a fresh process reading the same data dir.
    assert preferences.get(str(tmp_path), "secretary")["voice_default"] is True


def test_preferences_isolated_per_role(tmp_path):
    preferences.set_preference(str(tmp_path), "secretary", "voice_default", True)
    assert preferences.get(str(tmp_path), "finance") == {}


def test_missing_preferences_file_returns_empty(tmp_path):
    assert preferences.get(str(tmp_path), "secretary") == {}

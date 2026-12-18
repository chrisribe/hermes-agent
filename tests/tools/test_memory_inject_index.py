"""memory.inject_mode=index: MEMORY.md rides the prompt as short gists + file path; USER.md stays full."""
from types import SimpleNamespace

from agent.system_prompt import _memory_parts
from tools.memory_tool import MemoryStore


def _store(tmp_path, monkeypatch, memory=(), user=()):
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
    (tmp_path / "MEMORY.md").write_text("\n§\n".join(memory), encoding="utf-8")
    (tmp_path / "USER.md").write_text("\n§\n".join(user), encoding="utf-8")
    s = MemoryStore()
    s.load_from_disk()
    return s


def _agent(store, mode):
    return SimpleNamespace(_memory_store=store, _memory_enabled=True, _user_profile_enabled=True,
                           _memory_inject_mode=mode, _memory_manager=None)


def test_index_gists_strip_tag_and_truncate(tmp_path, monkeypatch):
    s = _store(tmp_path, monkeypatch, memory=["[pantry] Dell A/V quick ref: webcam /dev/video0 external cam /dev/video2",
                                              "Cat name: Zelda."])
    block = s.format_index_for_system_prompt("memory")
    assert str(tmp_path / "MEMORY.md") in block
    assert "- Dell A/V quick ref: webcam /dev/video0…" in block
    assert "- Cat name: Zelda\n" in block + "\n"
    assert "[pantry]" not in block and "/dev/video2" not in block


def test_index_mode_keeps_user_profile_full(tmp_path, monkeypatch):
    s = _store(tmp_path, monkeypatch, memory=["Prod TSquirrel SSH from this machine works via key /secret/path"],
               user=["Prefers concise KISS replies with explicit done/not-done status"])
    parts = "\n".join(_memory_parts(_agent(s, "index")))
    assert "explicit done/not-done status" in parts          # USER.md full
    assert "/secret/path" not in parts and "index only" in parts  # MEMORY.md gisted


def test_full_mode_unchanged(tmp_path, monkeypatch):
    s = _store(tmp_path, monkeypatch, memory=["Prod SSH key lives at /secret/path for the box"])
    parts = "\n".join(_memory_parts(_agent(s, "full")))
    assert "/secret/path" in parts and "index only" not in parts


def test_empty_memory_index_is_none(tmp_path, monkeypatch):
    assert _store(tmp_path, monkeypatch).format_index_for_system_prompt("memory") is None

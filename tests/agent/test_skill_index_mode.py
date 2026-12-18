"""skills.index_mode: full / names / off rendering of the system-prompt skill index."""
from agent.prompt_builder import _render_skills_index

CATS = {"productivity": [("docx", "Word docs"), ("pptx", "Slides")], "general": [("caveman", "Terse mode")]}


def test_full_keeps_descriptions():
    out = _render_skills_index(CATS, None, None)
    assert "- docx: Word docs" in out and "MUST load" in out


def test_names_drops_descriptions_keeps_every_name():
    out = _render_skills_index(CATS, None, None, index_mode="names")
    assert "Word docs" not in out and "MUST load" not in out and "[names only]" not in out
    for name in ("docx", "pptx", "caveman"):
        assert name in out
    assert len(out) < len(_render_skills_index(CATS, None, None))


def test_names_keeps_unloadable_note():
    out = _render_skills_index(CATS, None, None, unloadable=["dup"], index_mode="names")
    assert "A copy of dup" in out


def test_off_is_pointer_only():
    out = _render_skills_index(CATS, None, None, index_mode="off")
    assert "skills_list" in out and "docx" not in out


def test_index_mode_config(monkeypatch):
    import agent.skill_utils as su
    for raw, want in (("names", "names"), ("OFF", "off"), ("bogus", "full"), (None, "full")):
        monkeypatch.setattr(su, "_skills_cfg_get", lambda key, _r=raw: _r)
        assert su.get_skill_index_mode() == want


def test_delta_parser_reads_names_mode_index():
    from agent.skills_index_delta import index_entries
    out = _render_skills_index(CATS, None, None, index_mode="names")
    assert set(index_entries(out)) == {"docx", "pptx", "caveman"}
    assert set(index_entries(_render_skills_index(CATS, None, None))) == {"docx", "pptx", "caveman"}

#!/usr/bin/env python3
"""Speed fix: the FTS-path word items and the edited-file secret verdict persist between asks, keyed by file
content, and a planted secret is held exactly as before. No network.

    python3 -m pytest skills/super-jev/tests/test_speedfix_cache.py -q
"""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))
spec = importlib.util.spec_from_file_location("ask_speedfix", SKILL / "ask.py")
ask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ask)

PLANTED = "sk-live-" + "a1B2c3D4e5" * 4  # fake key, built at run time


def _cache(files):
    return {str(f): {"sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "pass": True} for f in files}


def _notes(tmp_path):
    d = tmp_path / "notes"
    d.mkdir()
    clean, bad = d / "design.md", d / "keys.md"
    clean.write_text("# Design log\nThe builder playbook lists release traps.\n")
    bad.write_text("# Keys\nbuilder playbook release traps\napi_key = " + PLANTED + "\n")
    return clean, bad


def test_unvouched_items_persist_and_a_planted_secret_stays_held(tmp_path, monkeypatch):
    clean, bad = _notes(tmp_path)
    entries = _cache([clean, bad])
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: entries)
    store = tmp_path / "item-cache.json"
    q = "builder playbook release traps"

    held1 = []
    found1 = [p for _, p, _ in ask.word_search(q, ["p1"], item_cache=store, held=held1)]
    assert found1 == [str(clean)] and held1 == [str(bad)]
    assert store.exists() and PLANTED not in store.read_text()  # no word of a held file is kept

    def boom(*a, **k):
        raise AssertionError("re-indexed an unchanged file")
    monkeypatch.setattr(ask, "_index_item", boom)
    held2 = []
    found2 = [p for _, p, _ in ask.word_search(q, ["p1"], item_cache=store, held=held2)]
    assert (found2, held2) == (found1, held1)  # served from the cache, same answer


def test_a_cached_clean_item_is_not_reused_for_new_secret_bytes(tmp_path, monkeypatch):
    clean, bad = _notes(tmp_path)
    entries = _cache([clean])
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: entries)
    store = tmp_path / "item-cache.json"
    q = "builder playbook release traps"
    assert [p for _, p, _ in ask.word_search(q, ["p1"], item_cache=store)] == [str(clean)]
    # The note gains a secret and is re-reviewed (entry sha follows the bytes): the cached item is for the old sha.
    clean.write_text(clean.read_text() + "api_key = " + PLANTED + "\n")
    entries.update(_cache([clean]))
    held = []
    assert ask.word_search(q, ["p1"], item_cache=store, held=held) == []
    assert held == [str(clean)]


def test_edited_secret_verdict_is_remembered_but_still_blocks(tmp_path, monkeypatch):
    clean, bad = _notes(tmp_path)
    cdir = tmp_path / "prepare-cache"
    cdir.mkdir()
    (cdir / "p1-report.json").write_text(json.dumps({"pointer": "p1", "principals": ["me"], "roots": [str(tmp_path / "notes")]}))
    monkeypatch.setattr(ask.prepare_bulk, "CACHE_DIR", cdir)
    entries = _cache([clean, bad])
    clean.write_text(clean.read_text() + "More about the builder playbook.\n")  # edited since review
    bad.write_text(bad.read_text() + "edited too\n")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: entries)
    memo = tmp_path / "clean-ok.json"
    monkeypatch.setitem(ask._CLEAN, "file", str(memo))
    monkeypatch.setitem(ask._CLEAN, "data", None)
    monkeypatch.setitem(ask._CLEAN, "dirty", False)
    ask._EDITED_MEMO[0] = None

    first = ask.edited_held(["p1"])
    assert first["secret"] == [str(bad)] and first["refresh"] == [] and first["stuck"] == []
    assert memo.exists() and PLANTED not in memo.read_text()

    monkeypatch.setitem(ask._CLEAN, "data", None)  # a new process: the memo is read back from disk
    calls = []
    real = ask.clean_text
    monkeypatch.setattr(ask, "clean_text", lambda *a, **k: calls.append(a) or real(*a, **k))
    second = ask.edited_held(["p1"])
    assert second == first and calls == []  # same verdict, no rescan of unchanged bytes
    bad.write_text("# Keys\nnothing here\n")  # edited again, now clean: the old verdict must not stick
    third = ask.edited_held(["p1"])
    assert third["secret"] == []  # clean now: readable like any edited note, no longer held

#!/usr/bin/env python3
"""The index is checked file by file at every ask: an edit, an add, a delete, a held secret or a damaged index shows in
the next answer, with no updater run in between. Made-up files and a stub judge, no network, no spend.

    python3 -m pytest skills/super-jev/tests/test_index_freshness.py -q
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_index_read_path import PLANTED, PRINCIPAL, Rig, ask, ask_it, build, flag, sync  # noqa: E402
from file_index import FileIndex  # noqa: E402

pytestmark = pytest.mark.real_toc
KEY = "sk-" + "ant-" + "api03-" + "Zq8Lw3Vn6Rt1Xc9Bm4Kj7Hg2Fd5Sa0Pq"  # made up, joined so no scanner reads it as one


@pytest.fixture
def world(tmp_path, monkeypatch):
    notes, names, sdir = build(tmp_path, monkeypatch, 40)
    rig = Rig(monkeypatch, notes, names)
    sync(sdir)
    flag(monkeypatch, True)
    return notes, names, sdir, rig


def stage(sdir):
    return json.loads((sdir / "traces.jsonl").read_text().splitlines()[-1])["stages"]


def shown(out, name):
    return re.findall(rf"^\s*\d\.\d\d\s+(/\S*{re.escape(name)})", out, re.M)  # the answer's file rows


def test_an_edit_is_found_by_its_new_words_and_not_by_its_old_ones(world, capsys):
    notes, _names, sdir, _rig = world
    note = next(notes.rglob("note-00007.md"))
    note.write_text("# Note 7\nthe brindlewick tollhouse opens at noon\n")
    assert shown(ask_it("when does the brindlewick tollhouse open", sdir, capsys)[1], note.name)
    st = stage(sdir)
    assert st["index"]["used"] is True and st["index"]["fts"]["edited"] == 1
    gone = next(notes.rglob("zorblax.md"))
    gone.write_text("# other\nnothing of the kind\n")
    assert not shown(ask_it("quenth shipment arrive", sdir, capsys)[1], gone.name)


def test_an_edit_that_puts_size_and_mtime_back_is_still_seen(world, capsys):
    notes, _names, sdir, _rig = world
    note = next(notes.rglob("zorblax.md"))
    st, old = note.stat(), note.read_text()
    ask_it(PLANTED[0][0], sdir, capsys)
    note.write_text(old.replace("quenth", "frumil"))
    os.utime(note, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert note.stat().st_size == st.st_size and note.stat().st_mtime_ns == st.st_mtime_ns
    assert shown(ask_it("frumil shipment", sdir, capsys)[1], note.name)
    assert stage(sdir)["index"]["fts"]["edited"] == 1


def test_a_deleted_file_is_not_listed(world, capsys):
    notes, _names, sdir, _rig = world
    gone = next(notes.rglob("plimbus.md"))
    gone.unlink()
    assert gone.name not in ask_it(PLANTED[1][0], sdir, capsys)[1]


def test_an_added_file_is_found_as_soon_as_its_set_lists_it(world, monkeypatch, capsys):
    notes, names, sdir, rig = world
    new = notes / "p1" / "fresh.md"
    new.write_text("# fresh\nthe quorndle ferry leaves from pier nine\n")
    assert not shown(ask_it("where does the quorndle ferry leave from", sdir, capsys)[1], new.name)  # not reviewed: never read
    cache = ask.prepare_bulk.CACHE_DIR / "p1.json"
    rows = json.loads(cache.read_text())
    rows[str(new)] = {"sha256": hashlib.sha256(new.read_bytes()).hexdigest(), "pass": True, "description": "fresh", "question": ""}
    dropped = next(p for p in rows if p.endswith("plimbus.md"))
    del rows[dropped]  # the refresh also left a file out
    cache.write_text(json.dumps(rows))
    monkeypatch.setattr(ask, "engine_visible", lambda principal: {n: 2 if n == "p1" else 1 for n in names})  # the refresh's generation
    rig.opened.clear()
    assert shown(ask_it("where does the quorndle ferry leave from", sdir, capsys)[1], new.name)
    st = stage(sdir)["index"]
    assert st["used"] is True and st["fts"]["edited"] == 1  # only the new file is read for the search, not its whole set
    assert not shown(ask_it(PLANTED[1][0], sdir, capsys)[1], "plimbus.md")


def test_a_secret_written_into_an_indexed_file_is_held_at_once(world, capsys):
    notes, _names, sdir, _rig = world
    note = next(notes.rglob("wumpet.md"))
    note.write_text(note.read_text() + f"\napi key: {KEY}\n")
    out = ask_it(PLANTED[2][0], sdir, capsys)[1]
    assert not shown(out, note.name) and f"HELD  {note}" in out and KEY not in out
    kept = [p for p in sdir.iterdir() if p.is_file() and KEY.encode() in p.read_bytes()]
    assert kept == []


def test_two_principals_see_only_their_own_files(world, tmp_path, monkeypatch, capsys):
    notes, names, sdir, rig = world
    other = sdir.parent / "other"
    owner = next(notes.rglob("glorpen.md")).parent.name
    rig.names = [n for n in names if n != owner]  # the second principal has every set but this one
    assert ask.index_sync("other", other) == 0
    capsys.readouterr()
    ask.lookup(PLANTED[3][0], "other", other)
    assert "glorpen.md" not in capsys.readouterr().out
    rig.names = names
    assert shown(ask_it(PLANTED[3][0], sdir, capsys)[1], "glorpen.md")


def test_a_profile_written_after_the_update_makes_its_folder_a_persons_at_once(world, monkeypatch, capsys):
    notes, _names, sdir, _rig = world
    for who, rel in ("nora", "mother"), ("sam", "brother"):  # two folders of one set, connected before they had a PROFILE
        d = notes / "p0" / who
        d.mkdir()
        (d / "visits.md").write_text(f"# visits\nthe tremblay clinic saw {who} in March\n")
    cache = ask.prepare_bulk.CACHE_DIR / "p0.json"
    rows = json.loads(cache.read_text())
    for f in notes.glob("p0/*/visits.md"):
        rows[str(f)] = {"sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "pass": True, "description": f.parent.name, "question": ""}
    cache.write_text(json.dumps(rows))
    sync(sdir)
    for who, rel in ("nora", "mother"), ("sam", "brother"):
        (notes / "p0" / who / "PROFILE.md").write_text(f"# {who}\nRelation: {rel}\n")
    out = ask_it("tremblay clinic march visits for my mom", sdir, capsys)[1]
    assert shown(out, "nora/visits.md") and "/sam/" not in out
    assert stage(sdir)["index"]["fts"]["used"] is True


def test_a_known_edited_file_does_not_start_the_updater_at_every_ask(world, monkeypatch, capsys):
    notes, _names, sdir, _rig = world
    next(notes.rglob("zorblax.md")).write_text("# zorblax\nzorblax quenth shipment arrives on the ninth of June\n")
    sync(sdir)  # the updater knows it is edited
    ask_it(PLANTED[0][0], sdir, capsys)
    spawned = []
    monkeypatch.setattr(ask, "spawn_index_updater", lambda p: spawned.append(p))
    assert shown(ask_it(PLANTED[0][0], sdir, capsys)[1], "zorblax.md") and spawned == []


def test_an_index_damaged_inside_still_answers(world, capsys):
    notes, _names, sdir, _rig = world
    idx = FileIndex(PRINCIPAL, sdir / "index.sqlite")
    idx.db.execute("DROP TABLE fts_map"); idx.db.commit(); idx.close()
    assert shown(ask_it(PLANTED[4][0], sdir, capsys)[1], "snarfle.md")
    (sdir / "index.sqlite").write_bytes((sdir / "index.sqlite").read_bytes()[:9000])
    assert shown(ask_it(PLANTED[4][0], sdir, capsys)[1], "snarfle.md")


def test_an_index_nobody_synced_for_days_is_used_and_right(world, capsys):
    notes, _names, sdir, _rig = world
    idx = FileIndex(PRINCIPAL, sdir / "index.sqlite")
    idx.db.execute("UPDATE meta SET v='1' WHERE k='synced_at'"); idx.db.commit(); idx.close()
    assert shown(ask_it(PLANTED[2][0], sdir, capsys)[1], "wumpet.md")
    assert stage(sdir)["index"]["used"] is True


def test_harness_only_starts_no_navigation_command(monkeypatch, tmp_path):
    """The command may be any script, an old one too: with the judge off it is not started at all."""
    exp = Path(ask.__file__).resolve().parents[2] / "experiments" / "verified-pointer-memory"
    monkeypatch.syspath_prepend(str(exp))
    import cli
    import service
    started = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: started.append(a))
    monkeypatch.setenv("SUPERJEV_HARNESS_ONLY", "1")
    got = {}
    for one in ("navigate_provider", "navigate_many_provider"):
        monkeypatch.setattr(service.Service, "__init__", lambda self, *a, **k: got.update(k))
        monkeypatch.setattr(service.Service, "recipe", lambda self, *a: {"status": "no-recipe"})
        cli.run({"action": "recipe", "pointer": "p", "principal": "me"},
                {"db": "x", "registry": "x", "cacheTtlSeconds": 1, "reviewTtlSeconds": 1, "providerTimeoutSeconds": 1,
                 "navigationCommand": ["x"], "retrievalCommand": ["x"]})
    assert "harness-only" in got["navigate_provider"]("q", {}, None)["reason"]
    assert [r["status"] for r in got["navigate_many_provider"]("q", [{}, {}], None)] == ["error", "error"]
    assert started == []

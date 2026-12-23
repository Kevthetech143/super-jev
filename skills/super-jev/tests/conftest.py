import json
import os
from pathlib import Path

import pytest


def _scrub_callers_settings():
    """The suite gives the same result whatever the caller's shell exports. Before any test module
    loads, clear the product's own settings: every SUPERJEV_* except SUPERJEV_TEST_* (developer test
    knobs), every judge profile's key and url variable, and SWEEP_BATCH (the one product setting without
    the prefix). The names come from judge_profiles.json, read directly: importing judge_profile first
    would read SUPERJEV_JUDGE before it is cleared. test/clean-env.ts is the same rule for npm test."""
    profiles = json.loads((Path(__file__).resolve().parent.parent / "judge_profiles.json").read_text())["profiles"]
    names = {"SWEEP_BATCH"}
    for profile in profiles.values():
        names.update(v for v in (profile.get("key_env"), profile.get("api_url_env")) if v)
    names.update(k for k in os.environ if k.startswith("SUPERJEV_") and not k.startswith("SUPERJEV_TEST_"))
    for name in names:
        os.environ.pop(name, None)


_scrub_callers_settings()
os.environ["SUPERJEV_WARM"] = "0"  # no test starts or uses a warm helper unless it asks for one (tests/test_warm.py)

# Heal state and prepare locks resolve to <state root> at import, and the scrub above leaves that the
# real ~/.local/state/super-jev. A test must never write there: the fixture below points every loaded
# copy at tmp, and the session-end check fails the run if anything in the real folders changed (a
# name appeared, vanished or got a new mtime), whether or not the folders existed before the run.
_REAL_HEAL_DIRS = [Path.home() / ".local/state/super-jev" / n for n in ("locks", "autoheal-state")]


def _snapshot(d):
    """{name: mtime_ns} of the folder and its entries, or None when the folder is absent."""
    try:
        snap = {".": d.stat().st_mtime_ns}
        for e in d.iterdir():
            try:
                snap[e.name] = e.stat().st_mtime_ns
            except OSError:
                snap[e.name] = None
        return snap
    except OSError:
        return None


_HEAL_DIRS_BEFORE = [_snapshot(d) for d in _REAL_HEAL_DIRS]
_SKILL_ROOT = str(Path(__file__).resolve().parent.parent)


@pytest.fixture(autouse=True)
def _heal_state_in_tmp(monkeypatch, tmp_path):
    import gc
    import sys
    import types
    # importlib copies (spec_from_file_location) are not in sys.modules; find them by type, once.
    if "mods" not in _heal_state_in_tmp.__dict__:
        _heal_state_in_tmp.mods = [o for o in gc.get_objects() if isinstance(o, types.ModuleType)]
    for mod in list(sys.modules.values()) + _heal_state_in_tmp.mods:
        f = getattr(mod, "__file__", None)
        if not f or not f.startswith(_SKILL_ROOT) or "/tests/" in f:
            continue
        if hasattr(mod, "LOCK_DIR"):
            monkeypatch.setattr(mod, "LOCK_DIR", tmp_path / "heal-locks")
        if hasattr(mod, "_OLD_STATE_DIR"):
            heal = tmp_path / "heal-state"
            monkeypatch.setattr(mod, "STATE_DIR", heal)
            monkeypatch.setattr(mod, "LOG_PATH", heal / "autoheal.log")


def pytest_sessionfinish(session, exitstatus):
    changed = [str(d) for d, was in zip(_REAL_HEAL_DIRS, _HEAL_DIRS_BEFORE) if _snapshot(d) != was]
    if changed:
        print(f"\nTEST ISOLATION BREACH: the run changed {changed} in the real state folder")
        session.exitstatus = 1

def pytest_configure(config):
    config.addinivalue_line("markers", "real_toc: keeps the real TOC search (no replay of faked navigate candidates)")
    config.addinivalue_line("markers", "real_code_ask: uses the real fleet jev lib; skips when the lib file is absent")
    config.addinivalue_line("markers", "shipped_table: reads the judge table this build ships, with no made-up large row")


_LARGE_ROW = Path(_SKILL_ROOT).parent.parent / "test" / "fixtures" / "large-row.json"


@pytest.fixture
def large_row(monkeypatch, tmp_path):
    """A made-up judge table for the tests that need a `large` size. The shipped table offers Small and Medium only (Large
    waits for its own test), but the mechanism behind a bigger size (the loaders, the read budget, the fallback to small, the
    setting that picks one) is still tested: against the shipped table plus one made-up `large` row on the Jev profile.
    judge_profile.PROFILES_PATH reads it, context_setting.NAMES names the size, and SJ_TABLE points a Node child process
    at it too (test/fixtures/judge-table-hook.cjs, preloaded with --require). The shipped table is never edited. Returns the
    table's path. Node twin: test/large-table.ts."""
    import sys
    sys.path.insert(0, _SKILL_ROOT)
    import context_setting
    import judge_profile
    data = json.loads(judge_profile.PROFILES_PATH.read_text())
    data["profiles"]["typesafe-jev"]["contexts"]["large"] = json.loads(_LARGE_ROW.read_text())
    table = tmp_path / "table-with-large.json"
    table.write_text(json.dumps(data))
    monkeypatch.setattr(judge_profile, "PROFILES_PATH", table)
    monkeypatch.setattr(context_setting, "NAMES", tuple(dict.fromkeys((*context_setting.NAMES, "large"))))
    monkeypatch.setenv("SJ_TABLE", str(table))
    return table


@pytest.fixture(autouse=True)
def _one_call_per_pointer(monkeypatch):
    """These suites fake one navigate/confirm call per pointer or file: the path
    SUPERJEV_BATCH_JEV=0 keeps and a failed batch falls back to. The batched path
    has its own tests (test_batch_jev.py), which turn it back on."""
    monkeypatch.setenv("SUPERJEV_BATCH_JEV", "0")


@pytest.fixture(autouse=True)
def _no_skill_catalog(monkeypatch):
    """Lookups never shell out to the live skills connector in tests; test_stale_quiet_and_skills.py
    turns it on with a faked catalog."""
    monkeypatch.setenv("SUPERJEV_SKILLS", "0")


@pytest.fixture(autouse=True)
def _no_live_shared_list(monkeypatch, tmp_path):
    """prepare_bulk shares the deployment's shared-pointers.json after a connect; tests never read
    the live list. test_share_pointers.py points it at its own file."""
    monkeypatch.setenv("SUPERJEV_SHARED_POINTERS", str(tmp_path / "no-shared-pointers.json"))


@pytest.fixture(autouse=True)
def _no_new_file_scan(monkeypatch):
    """Lookups never start the background new-file scan in tests; test_auto_heal.py calls it directly."""
    monkeypatch.setenv("SUPERJEV_NEW_FILE_SCAN", "0")


@pytest.fixture(autouse=True)
def _no_live_chat_config_or_launcher(monkeypatch, tmp_path):
    """--uninstall also removes the chat CLI's config (it holds an API key) and its launcher.
    No test may reach the real ones: both folders point into tmp unless a test sets its own."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-xdg-config"))
    monkeypatch.setenv("SUPERJEV_BIN_DIR", str(tmp_path / "no-bin"))


@pytest.fixture(autouse=True)
def _toc_read_list_replays_old_routing(request, monkeypatch):
    """The zoom now picks the read list (routing asks Jev nothing), for questions and claims. These suites were
    written when the read list came from each pointer's navigate candidates, which they fake: stand in for the
    zoom by listing those faked candidates (best first) that the zoom's store holds, so what they test (ranking,
    merging, filters and messages after the read list) is unchanged. test_toc_search.py, test_zoom_to_part.py and
    test_zoom.py (and tests marked real_toc) exercise the real zoom and are left alone."""
    if request.module.__name__.split(".")[-1] in ("test_toc_search", "test_zoom_to_part", "test_zoom") or request.node.get_closest_marker("real_toc"):
        return
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import zoom

    def replay(question, store, hits, ask_hooks, joins=(), word=None):
        caller = sys._getframe(1)
        mem, principal = caller.f_globals["memory"], caller.f_locals.get("principal")
        rows = []
        routed_now = set(caller.f_locals.get("nav_ptrs") or [])  # sets the ask itself routed: their files are `joins`
        for ptr in [p_ for p_ in caller.f_locals.get("search_pointers") or [] if p_ not in routed_now]:
            try:
                out = mem({"action": "navigate", "pointer": ptr, "principal": principal, "question": question,
                           "lastGood": True})
            except Exception:  # noqa: BLE001 -- a suite that fakes no navigate has no routed candidates
                continue
            if isinstance(out, dict) and out.get("status") == "candidates":
                rows += [(c["score"], c["originalPath"]) for c in out.get("candidates") or []
                         if isinstance(c, dict) and store.has(c.get("originalPath"))]
        routed = [p for _s, p in sorted(rows, key=lambda r: -r[0])]
        files = list(dict.fromkeys(routed + list(joins) + [p for _s, p, _ptr in hits]))
        top = [(p, sc) for sc, p in sorted(rows, key=lambda r: -r[0])]
        return files, [], {"pick": {"top": top}}

    monkeypatch.setattr(zoom, "run", replay)

# Tests that guard routing calls a question no longer makes. Skipped with the reason, never deleted.
_DROPPED = "dropped on purpose: no routing calls on question path"
_OLD_ROUTING = {
    "test_content_cost.py::test_pointer_without_any_question_word_is_not_routed": _DROPPED,
    "test_content_cost.py::test_synonym_keeps_the_pointer": _DROPPED,
}


def pytest_collection_modifyitems(items):
    for item in items:
        reason = _OLD_ROUTING.get(item.nodeid.split("tests/")[-1])
        if reason:
            item.add_marker(pytest.mark.skip(reason=reason))

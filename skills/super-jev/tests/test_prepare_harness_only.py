#!/usr/bin/env python3
"""Tests for harness-only connect/refresh writer selection, judge blocking, and built-in leak fixes.

    python3 -m pytest skills/super-jev/tests/test_prepare_harness_only.py -q
"""
import copy
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("prepare_bulk_ho", SKILL / "prepare_bulk.py")
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)
import connect_checked  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_settings(state_root: Path, principal: str, data: dict) -> None:
    d = state_root / principal
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(json.dumps(data))


def _forbid_model_and_judge(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not call model writer or paid judge")

    for owner, name in (
        (pb, "writer"),
        (pb, "gate"),
        (pb, "gate_many"),
        (pb, "gate_pack"),
        (pb, "navigate"),
        (connect_checked, "gate"),
    ):
        monkeypatch.setattr(owner, name, boom)


def _pretend_claude_installed(monkeypatch):
    real_which = pb.shutil.which
    monkeypatch.setattr(
        pb.shutil,
        "which",
        lambda name, *a, **k: "/usr/bin/claude" if name == "claude" else real_which(name, *a, **k),
    )


def _fake_memory(calls):
    def fake(req):
        calls.append(copy.deepcopy(req))
        if req.get("action") == "panel":
            return {"pointers": []}
        if "reviewed" not in req:
            return {
                "status": "preparation-required",
                "sources": [{"path": s["path"], "sha256": _sha(Path(s["path"]))} for s in req["sources"]],
            }
        return {"status": "registered", "pointer": req["pointer"], "sources": req["sources"]}

    return fake


def test_harness_only_principal_uses_builtin_without_mutating_recorded_writer(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "budget.md"
    note.write_text("# Budget\nMonthly limit is 400 dollars.\n")
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(pb, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "alice-notes",
        "--principal", "alice", "--no-connect",
    ])

    assert pb.main() == 0
    assert os.environ.get("SUPERJEV_HARNESS_ONLY") is None  # restored cleanly after run
    out = capsys.readouterr().out
    assert "writer: builtin (harness-only)" in out
    report = json.loads((cache_dir / "alice-notes-report.json").read_text())
    assert "writer" not in report  # auto-selected builtin does not permanently pin writer in recipe
    cache = json.loads((cache_dir / "alice-notes.json").read_text())
    assert cache[str(note)]["verdict"] == "QUOTED"
    assert cache[str(note)]["pass"] is True


def test_multi_principal_pointer_uses_builtin_when_any_principal_is_harness_only(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "shared"
    root.mkdir()
    (root / "guide.md").write_text("# Guide\nShared setup notes.\n")
    monkeypatch.setattr(pb, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "shared-guides",
        "--principal", "bob", "--principal", "alice", "--no-connect",
    ])

    assert pb.main() == 0
    assert "writer: builtin (harness-only)" in capsys.readouterr().out


def test_env_harness_only_uses_builtin_even_without_settings_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SUPERJEV_HARNESS_ONLY", "1")
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    (root / "a.md").write_text("# Note\nLocal text.\n")
    monkeypatch.setattr(pb, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "env-notes",
        "--principal", "carol", "--no-connect",
    ])

    assert pb.main() == 0
    assert os.environ.get("SUPERJEV_HARNESS_ONLY") == "1"  # preserved existing env value
    assert "writer: builtin (harness-only)" in capsys.readouterr().out


def test_harness_only_overrides_writer_command_env_and_sets_judge_door_env(tmp_path, monkeypatch, capsys):
    """SUPERJEV_WRITER_COMMAND in the environment must not bypass harness_only; SUPERJEV_HARNESS_ONLY=1
    must be set inside the run so any child judge subprocess is also blocked at the door."""
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.setenv("SUPERJEV_WRITER_COMMAND", "cheap-writer --json")
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    seen_env = []
    real_builtin = pb.builtin_writer

    def spy_builtin(items):
        seen_env.append(os.environ.get("SUPERJEV_HARNESS_ONLY"))
        return real_builtin(items)

    monkeypatch.setattr(pb, "builtin_writer", spy_builtin)

    root = tmp_path / "notes"
    root.mkdir()
    (root / "env.md").write_text("# Env\nWorks with writer env var set.\n")
    monkeypatch.setattr(pb, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "alice-envcmd",
        "--principal", "alice", "--no-connect",
    ])

    assert pb.main() == 0
    assert seen_env and all(v == "1" for v in seen_env)
    assert os.environ.get("SUPERJEV_HARNESS_ONLY") is None
    assert "writer: builtin (harness-only)" in capsys.readouterr().out


def test_refresh_replayed_recorded_model_writers_use_builtin_under_harness_only(tmp_path, monkeypatch, capsys):
    """Unattended --refresh (refresh_changed / auto_heal) replaying a pointer previously connected
    with writer='claude' or writerCommand must use builtin under harness_only without mutating the
    recorded recipe."""
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "log.md"
    note.write_text("# Log\nUpdated today.\n")

    for name, extra_recipe in (
        ("rec-claude", {"writer": "claude", "writerModel": "haiku"}),
        ("rec-cmd", {"writerCommand": "cheap-writer --json"}),
    ):
        cache_dir = tmp_path / f"cache-{name}"
        cache_dir.mkdir()
        (cache_dir / f"{name}.json").write_text(json.dumps({
            str(note): {"sha256": "old-sha", "description": "Old.", "pass": True},
        }))
        (cache_dir / f"{name}-report.json").write_text(json.dumps({
            "pointer": name, "roots": [str(root)], "principal": "alice", "principals": ["alice"],
            "approved": [str(note)], "connected": True, **extra_recipe,
        }))
        monkeypatch.setattr(pb, "CACHE_DIR", cache_dir)
        monkeypatch.setattr(sys, "argv", [
            "prepare_bulk.py", "--pointer", name, "--principal", "alice", "--refresh", "--no-connect",
        ])

        assert pb.main() == 0
        assert "writer: builtin (harness-only)" in capsys.readouterr().out
        report = json.loads((cache_dir / f"{name}-report.json").read_text())
        for k, v in extra_recipe.items():
            assert report.get(k) == v  # recorded recipe preserved if harness_only is later turned off
        cache = json.loads((cache_dir / f"{name}.json").read_text())
        assert cache[str(note)]["sha256"] == _sha(note)
        assert cache[str(note)]["verdict"] == "QUOTED"


def test_explicit_cli_model_writer_is_refused_under_harness_only(tmp_path, monkeypatch, capsys):
    """Explicitly passing --writer claude or --writer-command on CLI for a harness_only principal
    is refused up front rather than calling the paid judge or silently ignoring the flag."""
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    (root / "doc.md").write_text("# Doc\nHello.\n")
    monkeypatch.setattr(pb, "CACHE_DIR", tmp_path / "cache")

    for extra in (["--writer", "claude"], ["--writer-command", "cheap-writer --json"]):
        monkeypatch.setattr(sys, "argv", [
            "prepare_bulk.py", "--root", str(root), "--pointer", "alice-explicit",
            "--principal", "alice", "--no-connect", *extra,
        ])
        assert pb.main() == 2
        out = capsys.readouterr().out
        assert "harness_only" in out


def test_builtin_and_harness_only_ignore_stale_model_drafts_from_failed_paid_run(tmp_path, monkeypatch):
    """Regression: a prior failed paid run leaves <pointer>-drafts.json with model-written drafts.
    Re-running with --writer builtin or harness_only must ignore those model drafts instead of
    resuming them, failing the builtin quote match, and falling through to the paid judge."""
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "ops.md"
    note.write_text("# Ops\nRotate logs weekly.\n")

    for pointer, extra in (("p-explicit", ["--writer", "builtin"]), ("p-harness", [])):
        cache_dir = tmp_path / f"cache-{pointer}"
        cache_dir.mkdir()
        drafts_path = cache_dir / f"{pointer}-drafts.json"
        drafts_path.write_text(json.dumps({
            str(note): {
                "sha256": _sha(note),
                "draft": {
                    "path": str(note),
                    "description": "A model-written summary that does not match builtin_writer.",
                    "question": "How often should logs rotate?",
                },
            }
        }))
        monkeypatch.setattr(pb, "CACHE_DIR", cache_dir)
        monkeypatch.setattr(sys, "argv", [
            "prepare_bulk.py", "--root", str(root), "--pointer", pointer,
            "--principal", "alice", "--no-connect", *extra,
        ])
        assert pb.main() == 0
        assert not drafts_path.exists()
        cache = json.loads((cache_dir / f"{pointer}.json").read_text())
        assert cache[str(note)]["verdict"] == "QUOTED"


def test_builtin_mid_run_file_edit_never_falls_through_to_judge(tmp_path, monkeypatch):
    """If a file changes on disk between builtin drafting and stage-1 quote verification,
    use_builtin must reject it locally as CHANGED and never fall through to gate()."""
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "race.md"
    note.write_text("# Race\nOriginal text.\n")

    real_builtin = pb.builtin_writer
    calls = {"n": 0}

    def edit_after_first_draft(items):
        out = real_builtin(items)
        calls["n"] += 1
        if calls["n"] == 1:
            note.write_text("# Race\nEdited mid-run before stage-1 check.\n")
        return out

    monkeypatch.setattr(pb, "builtin_writer", edit_after_first_draft)
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(pb, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "race-notes",
        "--principal", "alice", "--writer", "builtin", "--no-connect",
    ])

    assert pb.main() == 1  # exception recorded, zero judge calls
    cache = json.loads((cache_dir / "race-notes.json").read_text())
    assert cache[str(note)]["verdict"] == "CHANGED"
    assert cache[str(note)]["pass"] is False


def test_non_harness_only_principal_still_uses_model_writer_and_gate(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_settings(state, "dana", {"harness_only": False})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "plan.md"
    note.write_text("# Plan\nShip Friday.\n")

    writer_calls, gate_calls = [], []
    monkeypatch.setattr(pb, "writer", lambda items, model, feedback=None: (
        writer_calls.append(model) or {
            str(note): {"path": str(note), "description": "Plan to ship Friday.", "question": "When do we ship?"}
        }
    ))
    monkeypatch.setattr(pb, "gate_pack", lambda items: {})
    monkeypatch.setattr(pb, "gate_many", lambda claims, path: None)
    monkeypatch.setattr(pb, "gate", lambda desc, path: (
        gate_calls.append(desc) or {"state": "SUPPORTED", "confidence": 0.95}
    ))
    monkeypatch.setattr(pb, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "dana-plan",
        "--principal", "dana", "--no-connect",
    ])

    assert pb.main() == 0
    assert writer_calls == ["haiku"]
    assert gate_calls


def test_harness_only_skips_findability_judge_calls(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    (root / "a.md").write_text("# Alpha\nFact A.\n")

    calls = []
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(pb, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(pb, "memory", _fake_memory(calls))
    monkeypatch.setattr(pb, "kick_index_updater", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "alice-find",
        "--principal", "alice", "--findability", "--no-shared",
    ])

    assert pb.main() == 0
    out = capsys.readouterr().out
    assert "harness-only mode (no judge call)" in out
    report = json.loads((cache_dir / "alice-find-report.json").read_text())
    assert report["findability"] == {"notRun": "harness-only mode (no judge call)"}


def test_refresh_legacy_report_under_harness_only_makes_no_judge_call(tmp_path, monkeypatch, capsys):
    """Replays a legacy report (no recorded writer) via --refresh for a harness_only principal."""
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    monkeypatch.delenv("SUPERJEV_WRITER_COMMAND", raising=False)
    _pretend_claude_installed(monkeypatch)
    _forbid_model_and_judge(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "log.md"
    note.write_text("# Log\nUpdated today.\n")
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "alice-log.json").write_text(json.dumps({
        str(note): {"sha256": "old-sha", "description": "Old.", "pass": True},
    }))
    (cache_dir / "alice-log-report.json").write_text(json.dumps({
        "pointer": "alice-log", "roots": [str(root)], "principal": "alice", "principals": ["alice"],
        "approved": [str(note)], "connected": True,
    }))
    monkeypatch.setattr(pb, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--pointer", "alice-log", "--principal", "alice", "--refresh", "--no-connect",
    ])

    assert pb.main() == 0
    assert "writer: builtin (harness-only)" in capsys.readouterr().out
    report = json.loads((cache_dir / "alice-log-report.json").read_text())
    assert "writer" not in report
    cache = json.loads((cache_dir / "alice-log.json").read_text())
    assert cache[str(note)]["sha256"] == _sha(note)
    assert cache[str(note)]["verdict"] == "QUOTED"

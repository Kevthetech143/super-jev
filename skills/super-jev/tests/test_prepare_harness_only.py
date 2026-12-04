#!/usr/bin/env python3
"""Tests for harness-only connect/refresh writer selection and stale-draft safety in prepare_bulk.py.

    python3 -m pytest skills/super-jev/tests/test_prepare_harness_only.py -q
"""
import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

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
    # bob has no settings.json at all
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
    assert "writer: builtin (harness-only)" in capsys.readouterr().out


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
        # Simulate a prior Haiku draft whose wording differs from builtin_writer's quote
        drafts_path.write_text(json.dumps({
            str(note): {
                "sha256": _sha(note),
                "draft": {
                    "path": str(note),
                    "description": "A Haiku-written summary that does not match builtin_writer.",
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


def test_explicit_writer_claude_is_not_overridden_by_harness_only(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_settings(state, "alice", {"harness_only": True})
    monkeypatch.setenv("SUPERJEV_STATE_DIR", str(state))
    monkeypatch.delenv("SUPERJEV_HARNESS_ONLY", raising=False)
    _pretend_claude_installed(monkeypatch)

    root = tmp_path / "notes"
    root.mkdir()
    note = root / "doc.md"
    note.write_text("# Doc\nHello.\n")

    writer_calls = []
    monkeypatch.setattr(pb, "writer", lambda items, model, feedback=None: (
        writer_calls.append(model) or {
            str(note): {"path": str(note), "description": "Greeting doc.", "question": "What does doc say?"}
        }
    ))
    monkeypatch.setattr(pb, "gate_pack", lambda items: {})
    monkeypatch.setattr(pb, "gate_many", lambda claims, path: None)
    monkeypatch.setattr(pb, "gate", lambda desc, path: {"state": "SUPPORTED", "confidence": 0.95})
    monkeypatch.setattr(pb, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(sys, "argv", [
        "prepare_bulk.py", "--root", str(root), "--pointer", "alice-explicit",
        "--principal", "alice", "--writer", "claude", "--no-connect",
    ])

    assert pb.main() == 0
    assert writer_calls == ["haiku"]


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

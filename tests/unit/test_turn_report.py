"""Unit tests for the deterministic completion report (turn_report)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.core.turn_report import (
    build_turn_report,
    capture_snapshot,
    diff_snapshots,
    extract_checks,
    extract_tool_changes,
    render_report_markdown,
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(root),
        check=True,
        capture_output=True,
    )


def _init_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")


def test_non_git_snapshot_detects_create_modify_delete(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("one", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("bye", encoding="utf-8")
    before = capture_snapshot(tmp_path)

    (tmp_path / "keep.txt").write_text("two changed", encoding="utf-8")
    (tmp_path / "gone.txt").unlink()
    (tmp_path / "new.txt").write_text("hello", encoding="utf-8")
    after = capture_snapshot(tmp_path)

    changes = {c["path"]: c["operation"] for c in diff_snapshots(before, after)}
    assert changes == {
        "gone.txt": "deleted",
        "keep.txt": "modified",
        "new.txt": "created",
    }


def test_git_snapshot_detects_bash_created_and_tracked_edit(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    before = capture_snapshot(tmp_path)

    (tmp_path / "tracked.py").write_text("x = 2\n", encoding="utf-8")
    (tmp_path / "crates").mkdir()
    (tmp_path / "crates" / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    after = capture_snapshot(tmp_path)

    changes = {c["path"]: c["operation"] for c in diff_snapshots(before, after)}
    assert changes["crates/Cargo.toml"] == "created"
    assert changes["tracked.py"] == "modified"


def test_git_snapshot_detects_modification_of_already_dirty_file(
    tmp_path: Path,
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "dirty.txt").write_text("base", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    (tmp_path / "dirty.txt").write_text("user change", encoding="utf-8")
    before = capture_snapshot(tmp_path)

    (tmp_path / "dirty.txt").write_text("agent change", encoding="utf-8")
    after = capture_snapshot(tmp_path)

    changes = {c["path"]: c["operation"] for c in diff_snapshots(before, after)}
    assert changes == {"dirty.txt": "modified"}


def test_extract_tool_changes_from_checkpoint_messages(tmp_path: Path) -> None:
    messages = [
        HumanMessage(content="do the task"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "write", "args": {"path": "a.txt"}, "id": "c1"},
                {"name": "edit", "args": {"path": "b.txt"}, "id": "c2"},
                {"name": "delete", "args": {"path": "c.txt"}, "id": "c3"},
                {
                    "name": "move",
                    "args": {"src": "old.txt", "dst": "new.txt"},
                    "id": "c4",
                },
            ],
        ),
        ToolMessage(content="Wrote 1 bytes", tool_call_id="c1"),
        ToolMessage(content="Edited", tool_call_id="c2"),
        ToolMessage(content="Denied by policy", tool_call_id="c3"),
        ToolMessage(content='{"moved": true}', tool_call_id="c4"),
    ]

    changes = extract_tool_changes(messages, tmp_path)
    by_path = {c["path"]: (c["operation"], c["tool"]) for c in changes}

    assert by_path["a.txt"] == ("created", "write")
    assert by_path["b.txt"] == ("modified", "edit")
    assert "c.txt" not in by_path  # denied calls are not changes
    assert by_path["old.txt"] == ("deleted", "move")
    assert by_path["new.txt"] == ("created", "move")


def test_extract_checks_parses_wrapped_bash_json(tmp_path: Path) -> None:
    payload = json.dumps({"stdout": "", "stderr": "", "exit_code": 0})
    failed = json.dumps({"stdout": "", "stderr": "boom", "exit_code": 2})
    messages = [
        HumanMessage(content="verify"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "bash", "args": {"command": "cargo check"}, "id": "b1"},
                {"name": "bash", "args": {"command": "cargo test"}, "id": "b2"},
            ],
        ),
        ToolMessage(
            content=f"[UNTRUSTED_CONTENT_START]\n{payload}\n[UNTRUSTED_CONTENT_END]",
            tool_call_id="b1",
        ),
        ToolMessage(
            content=f"[UNTRUSTED_CONTENT_START]\n{failed}\n[UNTRUSTED_CONTENT_END]",
            tool_call_id="b2",
        ),
    ]

    checks = extract_checks(messages)

    assert [(c["command"], c["exit_code"], c["ok"]) for c in checks] == [
        ("cargo check", 0, True),
        ("cargo test", 2, False),
    ]


def test_build_report_status_stopped_for_stop_reason_and_todos(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("base", encoding="utf-8")
    snapshot = capture_snapshot(tmp_path)
    (tmp_path / "a.txt").write_text("changed", encoding="utf-8")

    report = build_turn_report(
        snapshot=snapshot,
        messages=[
            HumanMessage(content="task"),
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "edit", "args": {"path": "a.txt"}, "id": "e1"},
                ],
            ),
            ToolMessage(content="Edited", tool_call_id="e1"),
        ],
        reply="Сделал часть работы.",
        stop_reason="recovery_stalled",
        todos=[
            {"id": "1", "content": "finish tests", "status": "pending"},
            {"id": "2", "content": "scaffold", "status": "completed"},
        ],
        tool_steps=[{"tool": "edit"}],
    )

    assert report["status"] == "stopped"
    assert report["files"] == [
        {"path": "a.txt", "operation": "modified", "tool": "edit"}
    ]
    assert report["remaining"] == ["finish tests"]
    assert report["stop_reason"] == "recovery_stalled"
    markdown = report["markdown"]
    assert "остановлена досрочно" in markdown
    assert "`a.txt` — изменён (edit)" in markdown
    assert "finish tests" in markdown
    assert "recovery_stalled" in markdown


def test_clean_natural_stop_is_completed() -> None:
    report = build_turn_report(
        messages=[HumanMessage(content="hi"), AIMessage(content="hello")],
        reply="hello",
        tool_steps=[],
    )
    assert report["status"] == "completed"
    assert report["files"] == []
    assert "Задача выполнена" in render_report_markdown(report)

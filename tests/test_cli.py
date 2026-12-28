"""The command that adapters run: one decision on stdout, or exit 2 and no decision."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_guard import cli

SOURCE = Path(__file__).resolve().parents[1] / "src"
REQUEST = {"version": 1, "harness": "test", "event": "pre_tool", "tool": "shell"}


def check(stdin: bytes) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "agent_guard.cli", "check"],
        input=stdin,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(SOURCE)},
        check=False,
    )


@pytest.mark.parametrize(
    ("command", "decision", "exit_code"),
    [
        ("git status", "allow", 0),
        ("gh pr create -R acme/app -t Title -b Body", "ask", 0),
        ("pr-voice-approve abc123", "deny", 1),
    ],
)
def test_each_decision_has_its_exit_code(command, decision, exit_code):
    done = check(json.dumps({**REQUEST, "input": {"command": command}}).encode())
    assert json.loads(done.stdout)["decision"] == decision
    assert done.returncode == exit_code


@pytest.mark.parametrize(
    ("stdin", "message"),
    [
        (b"", "invalid request JSON"),
        (b"{not json", "invalid request JSON"),
        (b"\xff\xfe", "agent-guard:"),
        (b"[]", "must be an object"),
        (b'{"version": 1}', "missing required field"),
        (json.dumps({**REQUEST, "version": 2}).encode(), "unsupported protocol version"),
        (json.dumps({**REQUEST, "event": "model_request"}).encode(), "unknown event"),
        (json.dumps({**REQUEST, "input": []}).encode(), "must be an object"),
        # A field that an adapter renames or reshapes must not look like harmless work.
        (json.dumps(REQUEST).encode(), "input.command"),
        (json.dumps({**REQUEST, "input": {"command": ["ls"]}}).encode(), "input.command"),
        (json.dumps({**REQUEST, "input": {"command": ""}}).encode(), "input.command"),
        (
            json.dumps({**REQUEST, "tool": "write", "input": {"content": "x"}}).encode(),
            "input.path",
        ),
        (json.dumps({**REQUEST, "tool": "edit", "input": {"path": 5}}).encode(), "input.path"),
        (
            json.dumps({**REQUEST, "tool": "patch", "input": {"patch_text": "+++ a"}}).encode(),
            "names no file",
        ),
        (b"[" * 200000, "agent-guard:"),
    ],
)
def test_a_request_that_cannot_be_read_gets_no_decision(stdin, message):
    done = check(stdin)
    assert done.returncode == 2
    assert done.stdout == b""
    assert message in done.stderr.decode()
    assert "Traceback" not in done.stderr.decode()


def test_a_defect_in_a_rule_gets_no_decision(monkeypatch, capsys):
    def broken(_request):
        raise KeyError("oops")

    monkeypatch.setattr(cli, "evaluate", broken)
    request = {**REQUEST, "input": {"command": "ls"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert cli.main(["check"]) == 2
    shown = capsys.readouterr()
    assert shown.out == ""
    assert "internal error" in shown.err


def test_the_rules_command_prints_the_names_that_results_use(capsys):
    assert cli.main(["rules"]) == 0
    assert capsys.readouterr().out.split() == [
        "no-self-approval",
        "human-pr-voice-approval",
        "no-ephemeral-artifacts",
        "no-secret-to-durable-memory",
        "one-retention-boundary-per-session",
    ]

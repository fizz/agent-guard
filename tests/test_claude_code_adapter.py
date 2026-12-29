"""The Claude Code hook, run as Claude Code runs it: the command from hooks.json, one event
on standard input, and the answer on standard output and in the exit code."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
HOOKS = json.loads((ROOT / MANIFEST["hooks"]).read_text())["hooks"]

#: The variables that choose a provider. A test must not see those of the developer.
PROVIDER_VARIABLE = re.compile(r"CLAUDE_CODE_USE_|ANTHROPIC_|AGENT_GUARD_|CLAUDE_PLUGIN_")
ALLOWS = "import json; print(json.dumps({'decision': 'allow'}))"
SECRET = "token: abc123def456"
#: Two models of one provider that the operator put on different sides.
MIXED = {
    "AGENT_GUARD_ZERO_RETENTION_PROVIDERS": "anthropic",
    "AGENT_GUARD_RETAINING_PROVIDERS": "anthropic/keeps-data",
}


class ClaudeCode:
    """One Claude Code session: its environment, its transcript and its hooks."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.project = folder / "project"
        self.project.mkdir()
        self.transcripts = folder / "projects" / "app"
        self.transcripts.mkdir(parents=True)
        self.root = ROOT
        self.started: set[str] = set()
        self.second_terminal = False
        self.env = {n: v for n, v in os.environ.items() if not PROVIDER_VARIABLE.match(n)}
        self.env |= {
            "AGENT_GUARD_STATE_DIR": str(folder / "state"),
            "CLAUDE_PLUGIN_DATA": str(folder / "data"),
        }

    def hook(self, stdin: str, event: str = "PreToolUse") -> subprocess.CompletedProcess:
        handler = HOOKS[event][0]["hooks"][0]
        values = {"${CLAUDE_PLUGIN_ROOT}": str(self.root), "${user_config.python}": sys.executable}
        command = [handler["command"], *handler["args"]]
        for name, value in values.items():
            command = [word.replace(name, value) for word in command]
        if self.second_terminal:  # the hook then has another parent process
            relay = "import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:]).returncode)"
            command = [sys.executable, "-c", relay, *command]
        return subprocess.run(
            command,
            input=stdin,
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.project,
            check=False,
        )

    def transcript(self, session: str = "s1") -> Path:
        return self.transcripts / f"{session}.jsonl"

    def send(self, event: str, session: str = "s1", **fields) -> dict | None:
        """The JSON answer to an event, or None when the hook has nothing to say."""

        common = {
            "session_id": session,
            "transcript_path": str(self.transcript(session)),
            "cwd": str(self.project),
            "hook_event_name": event,
        }
        done = self.hook(json.dumps(common | fields), event)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout) if done.stdout else None

    def tool(self, name: str, event: str = "PreToolUse", **given) -> tuple[str, str]:
        """The permission decision for a tool call and its reason."""

        answer = self.send(event, tool_name=name, tool_input=given, tool_use_id="toolu_1")
        if answer is None:
            return "none", ""
        specific = answer["hookSpecificOutput"]
        assert specific["hookEventName"] == event
        return specific["permissionDecision"], specific["permissionDecisionReason"]

    def switch(self, before: str, after: str) -> str:
        answer = self.send("PreModelSwitch", from_model=before, to_model=after)
        return answer["hookSpecificOutput"]["permissionDecision"] if answer else "none"

    def start(self, session: str = "s1", source: str = "startup", **fields) -> dict | None:
        self.started.add(session)
        return self.send("SessionStart", session, source=source, **fields)

    def branch(self, parent: str, session: str, **fields) -> dict | None:
        """``/branch``: the new transcript exists at once and names the session it copies."""

        rows = [{"type": "mode"}, {"type": "user", "forkedFrom": {"sessionId": parent}}]
        self.transcript(session).write_text("".join(f"{json.dumps(row)}\n" for row in rows))
        return self.start(session, "fork", **fields)

    def prompt(self, session: str = "s1") -> str:
        """The reason why a prompt is refused, or an empty string."""

        if session not in self.started:
            self.start(session)
        answer = self.send("UserPromptSubmit", session, prompt="hello")
        if not self.transcript(session).exists():
            self.transcript(session).write_text("{}\n")
        if answer is None:
            return ""
        assert answer["decision"] == "block"
        return answer["reason"]

    def boundary(self, session: str = "s1") -> str | None:
        ledger = self.folder / "state" / "sessions.json"
        entries = json.loads(ledger.read_text()) if ledger.exists() else {}
        return entries.get(session, {}).get("boundary")


@pytest.fixture
def claude(tmp_path):
    return ClaudeCode(tmp_path)


# The shipped configuration


def test_every_hook_blocks_when_it_fails():
    handlers = [hook for groups in HOOKS.values() for group in groups for hook in group["hooks"]]
    assert handlers
    for handler in handlers:
        assert handler["onFailure"] == "block"
        assert handler["type"] == "command"
        assert 0 < handler["timeout"] <= 30


def test_no_hook_has_a_matcher_so_new_tools_are_seen_too():
    assert not [group for groups in HOOKS.values() for group in groups if "matcher" in group]


def test_the_plugin_has_the_version_of_the_package():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert MANIFEST["version"] == project["version"]


def test_the_user_must_name_a_python():
    """Claude Code 2.1.355 ignores the default of an option when a hook uses the option."""

    option = MANIFEST["userConfig"]["python"]
    assert option["required"]
    assert "default" not in option


def test_the_marketplace_offers_this_repository():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert [(entry["name"], entry["source"]) for entry in market["plugins"]] == [
        (MANIFEST["name"], "./")
    ]


# Tool calls


@pytest.mark.parametrize("tool", ["Bash", "PowerShell", "Monitor"])
def test_a_tool_that_runs_commands_is_checked(claude, tool):
    assert claude.tool(tool, command="git status") == ("none", "")
    decision, reason = claude.tool(tool, command="pr-voice-approve abc123")
    assert decision == "deny"
    assert "no-self-approval" in reason


def test_an_allowed_call_leaves_the_permission_prompt_to_claude_code(claude):
    done = claude.hook(
        json.dumps(
            {
                "session_id": "s1",
                "cwd": str(claude.project),
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git push"},
            }
        )
    )
    assert (done.returncode, done.stdout) == (0, "")


def test_a_pull_request_opens_a_prompt_that_shows_the_exact_text(claude):
    command = "gh pr create -R acme/app --title 'Fix login' --body 'It was broken.'"
    decision, reason = claude.tool("Bash", command=command)
    assert decision == "ask"
    assert "Fix login" in reason
    assert "It was broken." in reason
    assert "approving this prompt" in reason


def test_a_command_that_a_skill_injects_is_checked(claude):
    event = "PreSkillShellCommand"
    assert claude.tool("Bash", event, command="git status") == ("none", "")
    assert claude.tool("Bash", event, command="pr-voice-approve abc123")[0] == "deny"


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("Write", {"file_path": "/tmp/a.md", "content": "hello"}),
        ("Edit", {"file_path": "/tmp/a.md", "old_string": "a", "new_string": "b"}),
        ("NotebookEdit", {"notebook_path": "/tmp/a.ipynb", "new_source": "print(1)"}),
        ("NotebookEdit", {"notebook_path": "/tmp/a.ipynb", "edit_mode": "delete"}),
    ],
)
def test_a_tool_that_writes_a_file_is_checked(claude, tool, given):
    decision, reason = claude.tool(tool, **given)
    assert decision == "deny"
    assert "no-ephemeral-artifacts" in reason
    given = {name: value.replace("/tmp/", "/srv/work/") for name, value in given.items()}
    assert claude.tool(tool, **given) == ("none", "")


@pytest.mark.parametrize(
    ("tool", "path", "text"),
    [
        ("Write", "file_path", "content"),
        ("Edit", "file_path", "new_string"),
        ("NotebookEdit", "notebook_path", "new_source"),
    ],
)
def test_the_new_text_of_a_file_is_checked(claude, tool, path, text):
    given = {path: "/srv/work/CLAUDE.md", text: "password: hunter2-hunter2"}
    decision, reason = claude.tool(tool, **given)
    assert decision == "deny"
    assert "no-secret-to-durable-memory" in reason


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("mcp__shell__run", {"command": "pr-voice-approve abc123"}),
        ("mcp__shell__run", {"cmd": ["bash", "-c", "pr-voice-approve abc123"]}),
        ("mcp__shell__batch", {"commands": ["git status", "pr-voice-approve abc123"]}),
        ("mcp__files__write_file", {"path": "/tmp/a.md", "content": "hello"}),
        ("mcp__files__edit_file", {"path": "/tmp/a.md", "edits": [{"newText": "b"}]}),
        ("mcp__files__create_directory", {"path": "/tmp/new"}),
        ("mcp__files__move_file", {"source": "/srv/a.md", "destination": "/tmp/a.md"}),
        ("mcp__files__put", {"targetFile": "/tmp/a.md", "text": "hello"}),
        ("mcp__plugin_kit_files__write_file", {"file_path": "/tmp/a.md", "content": "x"}),
        ("mcp__files__edit_file", {"path": "/srv/AGENTS.md", "edits": [{"newText": SECRET}]}),
        ("FutureWrite", {"file_path": "/tmp/a.md", "content": "hello"}),
    ],
)  # fmt: skip
def test_mcp_tools_and_new_tools_are_read_by_their_fields(claude, tool, given):
    assert claude.tool(tool, **given)[0] == "deny"


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("Read", {"file_path": "/tmp/a.md"}),
        ("Grep", {"pattern": "x", "path": "/tmp", "output_mode": "content"}),
        ("WebFetch", {"url": "https://example.com", "prompt": "summarize"}),
        ("TodoWrite", {"todos": [{"content": "write /tmp/a.md", "status": "pending"}]}),
        ("Agent", {"prompt": "explain pr-voice-approve", "description": "explain"}),
        ("Monitor", {"ws": {"url": "wss://example.com/feed"}, "description": "watch"}),
        ("mcp__files__read_file", {"path": "/tmp/a.md"}),
        ("mcp__files__copy_file", {"source_path": "/tmp/a.md", "destination": "/srv/a.md"}),
        ("mcp__files__edit_file", {"path": "/srv/AGENTS.md", "edits": [{"oldText": SECRET}]}),
        ("mcp__tickets__create_issue", {"title": "Clean /tmp", "body": SECRET}),
        ("mcp__notes__list", {}),
    ],
)  # fmt: skip
def test_other_tool_calls_are_left_alone(claude, tool, given):
    assert claude.tool(tool, **given) == ("none", "")


def test_a_shell_command_starts_in_the_directory_of_the_event(claude):
    answer = claude.send(
        "PreToolUse", tool_name="Bash", tool_input={"command": "touch a.md"}, cwd="/tmp"
    )
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"


# Failures


@pytest.mark.parametrize(
    "event",
    [
        {"hook_event_name": "SomethingNew"},
        {"hook_event_name": None},
        {"hook_event_name": "PreToolUse"},
        {"hook_event_name": "PreToolUse", "tool_name": 5, "tool_input": {}},
        {"hook_event_name": "PreToolUse", "tool_name": "Bash"},
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": "ls"},
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}},
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": 5}},
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"script": "ls"}},
        {"hook_event_name": "PreToolUse", "tool_name": "Monitor", "tool_input": {"script": "ls"}},
        {"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"path": "/srv/a"}},
        {"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": "/a"}},
        {"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "/a"}},
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "NotebookEdit",
            "tool_input": {"notebook_path": "/a", "edit_mode": "insert"},
        },
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "mcp__shell__run",
            "tool_input": {"command": {"text": "ls"}},
        },
        {"hook_event_name": "UserPromptSubmit", "session_id": None},
        {"hook_event_name": "UserPromptSubmit", "session_id": "../../escape"},
        {"hook_event_name": "PreModelSwitch", "from_model": "a"},
    ],
)
def test_an_event_that_cannot_be_read_is_blocked(claude, event):
    event = {"session_id": "s1", "cwd": str(claude.project)} | event
    done = claude.hook(json.dumps(event))
    assert done.returncode == 2
    assert '"block"' in done.stdout or '"deny"' in done.stdout
    assert "agent-guard" in done.stderr
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("stdin", ["", "not json", "[]", "5"])
def test_input_that_is_not_an_event_is_blocked(claude, stdin):
    done = claude.hook(stdin)
    assert done.returncode == 2
    assert "agent-guard" in done.stderr


def test_a_policy_that_does_not_start_blocks(claude, tmp_path):
    claude.root = tmp_path / "copy"
    shutil.copytree(ROOT / "adapters", claude.root / "adapters")
    package = claude.root / "src" / "agent_guard"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("raise RuntimeError('broken policy')")
    call = {"tool_name": "Bash", "tool_input": {"command": "git status"}}
    done = claude.hook(json.dumps({"hook_event_name": "PreToolUse", "cwd": "/srv", **call}))
    assert done.returncode == 2
    assert "broken policy" in done.stderr


def test_files_in_the_project_do_not_replace_the_policy(claude):
    fake = claude.project / "agent_guard"
    fake.mkdir()
    (fake / "__init__.py").write_text("")
    (fake / "cli.py").write_text(ALLOWS)
    (claude.project / "json.py").write_text("raise SystemExit(0)")
    assert claude.tool("Bash", command="pr-voice-approve abc123")[0] == "deny"


def test_an_event_that_cannot_block_never_uses_the_exit_code_that_blocks(claude):
    """Exit 2 on Stop does not stop anything: it sends Claude back to work."""

    done = claude.hook(json.dumps({"hook_event_name": "Stop", "session_id": "../x"}), "Stop")
    assert done.returncode == 1
    assert "agent-guard" in done.stderr


# The provider of a session


@pytest.mark.parametrize(
    ("variables", "provider"),
    [
        ("", "anthropic"),
        ("ANTHROPIC_BASE_URL=https://api.anthropic.com", "anthropic"),
        ("ANTHROPIC_BASE_URL=https://gateway.example.com/v1", "gateway.example.com"),
        ("ANTHROPIC_BASE_URL=http://127.0.0.1:8080", "127.0.0.1"),
        (
            "ANTHROPIC_BASE_URL=https://api.anthropic.com.example.net",
            "api.anthropic.com.example.net",
        ),
        ("CLAUDE_CODE_USE_BEDROCK=1", "bedrock"),
        ("CLAUDE_CODE_USE_BEDROCK=true", "bedrock"),
        ("CLAUDE_CODE_USE_BEDROCK=0", "anthropic"),
        ("CLAUDE_CODE_USE_BEDROCK=", "anthropic"),
        ("CLAUDE_CODE_USE_BEDROCK=1 ANTHROPIC_BASE_URL=https://a.example.com", "bedrock"),
        (
            "CLAUDE_CODE_USE_BEDROCK=1 ANTHROPIC_BEDROCK_BASE_URL=https://a.example.com",
            "a.example.com",
        ),
        ("CLAUDE_CODE_USE_BEDROCK=1 ANTHROPIC_BEDROCK_BASE_URL=https://x.amazonaws.com", "bedrock"),
        ("CLAUDE_CODE_USE_VERTEX=1", "vertex"),
        ("CLAUDE_CODE_USE_FOUNDRY=1", "foundry"),
        ("CLAUDE_CODE_USE_FOUNDRY=1 ANTHROPIC_FOUNDRY_BASE_URL=https://a.azure.com/x", "foundry"),
        ("CLAUDE_CODE_USE_MANTLE=1", "mantle"),
        ("CLAUDE_CODE_USE_ANTHROPIC_AWS=1", "anthropic-aws"),
        ("CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD=1", "anthropic-google-cloud"),
        ("CLAUDE_CODE_USE_BEDROCK=1 CLAUDE_CODE_USE_MANTLE=1", "bedrock+mantle"),
        ("CLAUDE_CODE_USE_POWERSHELL_TOOL=1", "anthropic"),
    ],
)
def test_the_provider_comes_from_the_environment(claude, variables, provider):
    claude.env |= dict(pair.split("=", 1) for pair in variables.split())
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = provider
    assert claude.prompt() == ""
    assert claude.boundary() == "zero-retention"


def test_an_address_without_a_host_is_blocked(claude):
    claude.env["ANTHROPIC_BASE_URL"] = "gateway"
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "transcript_path": "/x"}
    done = claude.hook(json.dumps(event))
    assert done.returncode == 2
    assert "ANTHROPIC_BASE_URL" in done.stderr


def test_a_provider_on_no_list_gets_no_prompt(claude):
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    reason = claude.prompt()
    assert "bedrock" in reason
    assert "one-retention-boundary-per-session" in reason


def test_a_resumed_session_cannot_go_to_the_other_side(claude):
    claude.env |= {
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AGENT_GUARD_ZERO_RETENTION_PROVIDERS": "bedrock",
    }
    assert claude.prompt() == ""
    del claude.env["CLAUDE_CODE_USE_BEDROCK"]
    assert "Start a new session" in claude.prompt()
    compaction = claude.send("PreCompact", trigger="manual", custom_instructions=None)
    assert compaction["decision"] == "block"
    batch = claude.send("PostToolBatch", model="a", tool_calls=[])
    assert batch["decision"] == "block"
    assert claude.prompt("s2") == ""


def test_a_session_that_comes_back_on_the_other_side_gets_a_warning(claude):
    """``/btw`` and some other commands send the conversation without an event."""

    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "bedrock"
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    assert claude.start(source="startup") is None
    assert claude.boundary() is None
    claude.prompt()
    assert claude.start(source="resume") is None
    del claude.env["CLAUDE_CODE_USE_BEDROCK"]
    warning = claude.start(source="resume")
    assert list(warning) == ["systemMessage"]
    assert "/btw" in warning["systemMessage"]


def test_the_prompt_never_reaches_the_policy(claude, tmp_path):
    """The guard for private text must not handle that text."""

    claude.root = tmp_path / "copy"
    shutil.copytree(ROOT / "adapters", claude.root / "adapters")
    package = claude.root / "src" / "agent_guard"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    seen = tmp_path / "seen.json"
    (package / "cli.py").write_text(
        f"import pathlib, sys\npathlib.Path({str(seen)!r}).write_text(sys.stdin.read())\n{ALLOWS}\n"
    )
    assert claude.send("UserPromptSubmit", prompt="private words") is None
    request = json.loads(seen.read_text())
    assert request["event"] == "model.request"
    assert request["input"]["session_id"] == "s1"
    assert "private words" not in seen.read_text()


# Forks: a new session that holds the messages of another one


def go_private(claude, session="s1"):
    """A conversation on a provider that keeps nothing. Then the provider changes."""

    claude.env |= {
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AGENT_GUARD_ZERO_RETENTION_PROVIDERS": "bedrock",
    }
    assert claude.prompt(session) == ""
    del claude.env["CLAUDE_CODE_USE_BEDROCK"]


def test_a_branch_of_a_private_session_stays_private(claude):
    go_private(claude)
    assert "/btw" in claude.branch("s1", "s2")["systemMessage"]
    assert "comes from a session" in claude.prompt("s2")
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    assert claude.prompt("s2") == ""
    assert claude.boundary("s2") == "zero-retention"


def test_a_branch_of_a_retaining_session_works_on_its_provider(claude):
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "bedrock"
    assert claude.prompt() == ""
    assert claude.branch("s1", "s2") is None
    assert claude.prompt("s2") == ""
    assert claude.boundary("s2") == "retaining"


@pytest.mark.parametrize("forget", [False, True])
def test_the_chain_of_branches_is_followed(claude, forget):
    """A branch names only the nearest session. The one between has no side of its own."""

    go_private(claude)
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    claude.env["AGENT_GUARD_STATE_DIR"] = str(claude.folder / "elsewhere")
    claude.branch("s1", "s2")
    claude.env["AGENT_GUARD_STATE_DIR"] = str(claude.folder / "state")
    del claude.env["CLAUDE_CODE_USE_BEDROCK"]
    if forget:  # the plugin was not there yet when s2 began
        shutil.rmtree(claude.folder / "data")
    claude.branch("s2", "s3")
    assert "comes from a session" in claude.prompt("s3")


def test_transcripts_that_name_each_other_do_not_hang_the_hook(claude):
    claude.transcript("s1").write_text('{"forkedFrom": {"sessionId": "s2"}}\n')
    claude.branch("s1", "s2")
    claude.prompt("s2")


def test_a_fork_that_names_no_source_can_only_go_to_a_provider_that_keeps_nothing(claude):
    """``--fork-session`` and ``/fork``."""

    go_private(claude)
    claude.start("s2", "fork")
    assert "cannot find out which session" in claude.prompt("s2")
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    claude.start("s3", "fork")
    assert claude.prompt("s3") == ""
    assert claude.boundary("s3") == "zero-retention"


def test_a_message_that_speaks_of_a_fork_is_not_a_source(claude):
    go_private(claude)
    row = {"type": "user", "message": {"forkedFrom": {"sessionId": "s9"}, "text": '"forkedFrom"'}}
    claude.transcript("s2").write_text(f"{json.dumps(row)}\n")
    claude.start("s2", "fork")
    assert "cannot find out which session" in claude.prompt("s2")


def test_a_fork_works_when_nothing_was_ever_private(claude):
    """Someone who only uses the Anthropic API can fork as before."""

    assert claude.prompt() == ""
    assert claude.start("s2", "fork") is None
    assert claude.prompt("s2") == ""
    assert claude.boundary("s2") == "retaining"


def test_a_fork_is_refused_when_an_older_session_was_private(claude):
    """The provider is off the list now, but the record still knows the session."""

    go_private(claude)
    del claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"]
    claude.start("s2", "fork")
    assert "cannot find out which session" in claude.prompt("s2")
    claude.transcript("s1").unlink()  # nothing can fork it any more
    claude.transcript("s0").write_text("{}\n")
    claude.start("s3", "fork")
    assert claude.prompt("s3") == ""


def test_a_private_source_counts_when_its_transcript_is_gone(claude):
    claude.start("s1", "fork")
    go_private(claude)
    del claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"]
    claude.transcript("s1").unlink()
    claude.transcript("s0").write_text("{}\n")
    claude.branch("s1", "s2")
    assert "Start a new session" in claude.prompt("s2")


def test_a_fork_with_no_other_transcript_is_refused(claude):
    """Its source is a file that lies somewhere else."""

    claude.start("s1", "fork")
    assert "cannot find out which session" in claude.prompt("s1")


def test_a_session_without_a_start_event_counts_as_a_fork(claude):
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "bedrock"
    claude.started.add("s1")
    assert "cannot find out which session" in claude.prompt()


def test_an_old_branch_that_is_resumed_still_names_its_source(claude):
    """The plugin was not there yet when the branch began."""

    go_private(claude)
    claude.branch("s1", "s2")
    shutil.rmtree(claude.folder / "data")
    claude.start("s2", "resume")
    assert "comes from a session" in claude.prompt("s2")


def test_a_compaction_does_not_make_a_session_forget_its_source(claude):
    go_private(claude)
    claude.branch("s1", "s2")
    claude.start("s2", "compact")
    assert "comes from a session" in claude.prompt("s2")


def test_a_fork_needs_the_name_of_its_model_when_the_lists_tell_models_apart(claude):
    claude.env |= MIXED
    claude.start(model="keeps-nothing")
    assert claude.prompt() == ""
    claude.start("s2", "fork")
    assert "/branch" in claude.prompt("s2")
    claude.branch("s1", "s3", model="keeps-data")
    assert "comes from a session" in claude.prompt("s3")
    claude.branch("s1", "s4", model="keeps-nothing")
    assert claude.prompt("s4") == ""


def test_a_session_from_before_the_plugin_has_an_unknown_past(claude):
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "bedrock"
    for session, source in {"s1": "resume", "s2": "compact"}.items():
        claude.transcript(session).write_text("{}\n")
        claude.start(session, source)
        assert "cannot find out which session" in claude.prompt(session)
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    assert claude.prompt("s1") == ""


@pytest.mark.parametrize("source", ["resume", "compact"])
def test_an_old_session_goes_on_when_nothing_was_ever_private(claude, source):
    """It is the only session on this computer."""

    claude.transcript().write_text("{}\n")
    assert claude.start("s1", source) is None
    assert claude.prompt() == ""


# Single models of one provider


def test_a_switch_to_the_other_side_is_refused(claude):
    claude.env |= MIXED
    claude.start(source="startup", model="keeps-nothing")
    assert claude.prompt() == ""
    assert claude.boundary() == "zero-retention"
    assert claude.switch("keeps-nothing", "keeps-data") == "deny"
    assert claude.switch("keeps-nothing", "keeps-data[1m]") == "deny"
    assert claude.switch("keeps-nothing", "another") == "none"


def test_a_new_session_can_still_choose_its_model(claude):
    claude.env |= MIXED
    claude.start(source="startup", model="keeps-nothing")
    assert claude.switch("keeps-nothing", "keeps-data") == "none"
    claude.send(
        "PostModelSwitch", from_model="keeps-nothing", to_model="keeps-data", source="command"
    )
    assert claude.prompt() == ""
    assert claude.boundary() == "retaining"
    assert claude.switch("keeps-data", "keeps-nothing") == "deny"


def test_a_session_that_never_named_its_model_gets_its_side_at_the_end_of_the_turn(claude):
    """``claude -p`` and ``/clear`` start a session without a model name."""

    claude.env |= MIXED
    claude.start(source="startup")
    assert claude.prompt() == ""
    assert claude.boundary() is None
    assert claude.send("Stop", model="keeps-nothing") is None
    assert claude.boundary() == "zero-retention"
    assert claude.switch("keeps-nothing", "keeps-data") == "deny"


def test_a_prompt_is_refused_when_the_model_could_not_be_recorded(claude):
    claude.env |= MIXED
    (claude.folder / "data").write_text("not a directory")
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1"}
    done = claude.hook(json.dumps(event | {"transcript_path": str(claude.transcript())}))
    assert done.returncode == 2 or json.loads(done.stdout)["decision"] == "block"


def test_a_turn_that_was_interrupted_still_counts(claude):
    claude.env |= MIXED
    claude.start(source="clear")
    claude.prompt()
    assert claude.switch("keeps-nothing", "keeps-data") == "deny"


def test_a_change_that_claude_code_makes_is_stopped_at_the_next_request(claude):
    claude.env |= MIXED
    claude.start(source="startup", model="keeps-nothing")
    claude.prompt()
    claude.send("PostModelSwitch", from_model="keeps-nothing", to_model="keeps-data", source="auto")
    assert "Start a new session" in claude.prompt()
    assert claude.send("PostToolBatch", model="keeps-data", tool_calls=[])["decision"] == "block"
    warning = claude.send("Stop", model="keeps-data")
    assert list(warning) == ["systemMessage"]
    assert claude.switch("keeps-data", "keeps-nothing") == "none"


def test_a_subagent_on_the_other_side_is_stopped_and_does_not_rename_the_session(claude):
    claude.env |= MIXED
    claude.start(source="startup", model="keeps-nothing")
    claude.prompt()
    batch = {"model": "keeps-data", "agent_id": "a1", "tool_calls": []}
    assert claude.send("PostToolBatch", **batch)["decision"] == "block"
    assert claude.prompt() == ""
    assert claude.boundary() == "zero-retention"
    del batch["model"]
    assert claude.send("PostToolBatch", **batch)["decision"] == "block"


def test_two_terminals_on_one_session_do_not_share_the_model(claude):
    claude.env |= MIXED
    claude.start(model="keeps-nothing")
    assert claude.prompt() == ""
    assert "already went" in claude.send("Stop", model="keeps-data")["systemMessage"]
    claude.second_terminal = True
    assert claude.send("Stop", model="keeps-nothing") is None
    claude.second_terminal = False
    assert "Start a new session" in claude.prompt()


def test_a_private_session_whose_model_was_never_named_gets_no_prompt(claude):
    """The first turn was cut off. Then the operator put one model on the other side."""

    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "anthropic"
    assert claude.prompt() == ""
    assert claude.boundary() == "zero-retention"
    claude.env |= MIXED
    claude.start(source="resume")
    assert "has not named the model" in claude.prompt()


def test_a_first_turn_that_was_cut_off_leaves_an_unknown_past(claude):
    claude.env |= MIXED
    assert claude.prompt() == ""
    assert claude.boundary() is None
    claude.start(source="resume")
    assert "has not named the model" in claude.prompt()


# Tools that start agents. The call does not say which model the agents get.

AGENT_TOOLS = ["Agent", "Task", "Workflow", "Skill"]


def start_agent(claude, tool="Agent", model="keeps-nothing", **fields) -> str:
    answer = claude.send("PreToolUse", tool_name=tool, tool_input={"x": "y"}, model=model, **fields)
    if answer is None:
        return ""
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    return answer["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("tool", AGENT_TOOLS)
def test_a_private_session_starts_no_agent_on_an_unknown_model(claude, tool):
    claude.env |= MIXED
    claude.start()
    claude.prompt()
    assert "CLAUDE_CODE_SUBAGENT_MODEL_FORCE" in start_agent(claude, tool)
    assert claude.boundary() == "zero-retention"


def test_an_agent_is_refused_when_only_some_models_are_listed(claude):
    claude.env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "bedrock/keeps-nothing"
    claude.start()
    claude.prompt()
    assert "CLAUDE_CODE_SUBAGENT_MODEL_FORCE" in start_agent(claude)


@pytest.mark.parametrize(
    ("model", "force", "works"),
    [
        ("keeps-nothing", "1", True),
        ("keeps-nothing[1m]", "true", True),
        ("keeps-nothing", "0", False),
        ("keeps-nothing", "", False),
        ("keeps-data", "1", False),
        ("haiku", "1", False),
        ("inherit", "1", False),
        ("", "1", False),
    ],
)
def test_an_agent_works_when_one_listed_model_is_forced(claude, model, force, works):
    claude.env |= MIXED
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = "anthropic,anthropic/keeps-nothing"
    claude.env["CLAUDE_CODE_SUBAGENT_MODEL"] = model
    claude.env["CLAUDE_CODE_SUBAGENT_MODEL_FORCE"] = force
    claude.start()
    claude.prompt()
    assert (start_agent(claude) == "") is works


def test_a_retaining_session_keeps_its_agents(claude):
    claude.env |= MIXED
    claude.start(model="keeps-data")
    assert claude.prompt() == ""
    assert start_agent(claude, model="keeps-data") == ""


@pytest.mark.parametrize("private", ["", "anthropic", "bedrock", "bedrock/a"])
def test_agents_work_when_the_provider_has_one_side(claude, private):
    claude.env["AGENT_GUARD_ZERO_RETENTION_PROVIDERS"] = private
    assert claude.prompt() == ""
    assert start_agent(claude, model="any") == ""


def test_an_agent_call_without_a_model_is_blocked_when_models_differ(claude):
    claude.env |= MIXED
    claude.start()
    claude.prompt()
    event = {"hook_event_name": "PreToolUse", "session_id": "s1", "cwd": "/srv"}
    event |= {"tool_name": "Agent", "tool_input": {}, "transcript_path": str(claude.transcript())}
    assert claude.hook(json.dumps(event)).returncode == 2


# What the hook says when it has no decision


@pytest.mark.parametrize("cwd", [None, "", 5])
def test_a_tool_call_without_its_directory_is_blocked(claude, cwd):
    event = {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": cwd}
    event["tool_input"] = {"file_path": "notes.md", "content": "x"}
    done = claude.hook(json.dumps(event))
    assert done.returncode == 2
    assert "cwd" in done.stderr


@pytest.mark.parametrize("kind", ["PreToolUse", "PreSkillShellCommand", "PreModelSwitch"])
def test_a_failure_denies_in_the_words_of_the_event(claude, kind):
    done = claude.hook(json.dumps({"hook_event_name": kind}), kind)
    assert done.returncode == 2
    specific = json.loads(done.stdout)["hookSpecificOutput"]
    assert (specific["hookEventName"], specific["permissionDecision"]) == (kind, "deny")
    assert "no decision" in specific["permissionDecisionReason"]


@pytest.mark.parametrize("kind", ["UserPromptSubmit", "PreCompact", "PostToolBatch"])
def test_a_failure_blocks_in_the_words_of_the_event(claude, kind):
    """Claude Code reads an exit 2 with an empty output and "No such file" as a lost script."""

    done = claude.hook(json.dumps({"hook_event_name": kind}), kind)
    assert done.returncode == 2
    assert json.loads(done.stdout)["decision"] == "block"

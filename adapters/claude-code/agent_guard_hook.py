"""The Claude Code hook for agent-guard.

Claude Code runs this file for each event in hooks.json. The event arrives as JSON on
standard input. The hook turns it into requests for ``agent-guard check`` and turns the
decision back into the answer that the event accepts. It says nothing when the policy
allows an action, so the permission settings of Claude Code still apply. When the hook
cannot read an event, it refuses the action and exits with code 2.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]

TOOL_EVENTS = {"PreToolUse", "PreSkillShellCommand"}
#: Claude Code sends the conversation to a model right after these events.
REQUEST_EVENTS = {"UserPromptSubmit", "PreCompact", "PostToolBatch", "PreModelSwitch"}
#: Claude Code does not let a hook block these. Exit 2 on Stop even starts another turn.
REPORT_EVENTS = {"SessionStart", "PostModelSwitch", "Stop"}

#: The tools that write one file: the name for the policy, the path and the new text.
FILE_TOOLS = {
    "Write": ("write", "file_path", "content"),
    "Edit": ("edit", "file_path", "new_string"),
    "NotebookEdit": ("edit", "notebook_path", "new_source"),
}

#: MCP servers choose their own names, so other tools are read by the names of their fields.
COMMAND_FIELDS = {"command", "cmd", "commands"}
TEXT_FIELDS = {"content", "contents", "text", "filetext", "newstring", "newstr", "newtext", "edits"}
PATH_FIELD = re.compile(
    r"(?!old|source|src|from|input|profile).*(?:path|file|filename)|destination"
)
WRITE_WORDS = set(
    "append copy create download edit export insert mkdir move patch put rename replace save "
    "touch update write".split()
)

#: The tools that start agents, or can. The call does not name the model of the agents.
AGENT_TOOLS = {"Agent", "Task", "Workflow", "Skill"}

#: Provider, the variable that selects it, the variable for its address, and its own hosts.
PROVIDERS = (
    ("bedrock", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_BEDROCK_BASE_URL", ".amazonaws.com"),
    ("mantle", "CLAUDE_CODE_USE_MANTLE", "ANTHROPIC_BEDROCK_MANTLE_BASE_URL", ".api.aws"),
    ("vertex", "CLAUDE_CODE_USE_VERTEX", "ANTHROPIC_VERTEX_BASE_URL", ".googleapis.com"),
    ("foundry", "CLAUDE_CODE_USE_FOUNDRY", "ANTHROPIC_FOUNDRY_BASE_URL", ".azure.com"),
    ("anthropic-aws", "CLAUDE_CODE_USE_ANTHROPIC_AWS", "ANTHROPIC_AWS_BASE_URL", ".api.aws"),
    ("anthropic-google-cloud", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
     "ANTHROPIC_GOOGLE_CLOUD_BASE_URL", ".googleapis.com"),
)  # fmt: skip
#: The Anthropic API, when no variable selects another provider.
DIRECT = ("anthropic", "", "ANTHROPIC_BASE_URL", ".anthropic.com")

LISTS = ("AGENT_GUARD_ZERO_RETENTION_PROVIDERS", "AGENT_GUARD_RETAINING_PROVIDERS")
RULE = "one-retention-boundary-per-session"


def is_on(variable: str) -> bool:
    return os.environ.get(variable, "").strip().lower() in ("1", "true", "yes", "on")


def entries(variable: str) -> list[str]:
    return [entry.strip() for entry in os.environ.get(variable, "").lower().split(",")]


def text_field(fields: dict, name: str) -> str:
    value = fields.get(name)
    if not isinstance(value, str):
        raise ValueError(f"the event has no text in {name!r}")
    return value


def check(request: dict) -> dict:
    """Ask the policy. It starts in the plugin directory, so no project file can replace it."""

    done = subprocess.run(
        [sys.executable, "-m", "agent_guard.cli", "check"],
        input=json.dumps({"version": 1, "harness": "claude-code", **request}),
        capture_output=True,
        encoding="utf-8",
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=False,
    )
    try:
        result = json.loads(done.stdout)
        known = result["decision"] in ("allow", "ask", "deny") and done.returncode in (0, 1)
    except (ValueError, KeyError, TypeError):
        known = False
    if not known:
        shown = done.stderr.strip().splitlines() or [f"exit code {done.returncode}"]
        raise ValueError(shown[-1])
    return result


# Tool calls


def plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def texts(value: object) -> list[str]:
    """Every text in a field, without the old text that an edit takes away."""

    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for key, v in value.items() if not plain(key).startswith("old") for t in texts(v)]
    return [text for item in value for text in texts(item)] if isinstance(value, list) else []


def shell_text(name: str, value: object) -> str:
    if isinstance(value, list) and all(isinstance(word, str) for word in value):
        return "\n".join(value) if name == "commands" else shlex.join(value)
    if not isinstance(value, str):
        raise ValueError(f"the field {name!r} is not a command")
    return value


def tool_requests(name: str, given: dict) -> list[tuple[str, dict]]:
    """The (tool, input) pairs of a tool call, in the terms of the policy."""

    # A Monitor call has a command or a WebSocket to listen to.
    if name in ("Bash", "PowerShell") or (name == "Monitor" and "ws" not in given):
        return [("shell", {"command": text_field(given, "command")})]
    if name in FILE_TOOLS:
        tool, path, text = FILE_TOOLS[name]
        content = "" if given.get("edit_mode") == "delete" else text_field(given, text)
        return [(tool, {"path": text_field(given, path), "content": content})]
    fields = {plain(field): value for field, value in given.items()}
    requests = [
        ("shell", {"command": shell_text(field, value)})
        for field, value in fields.items()
        if field in COMMAND_FIELDS and value
    ]
    words = re.findall(r"[A-Z]?[a-z]+", name.rpartition("__")[2])
    if TEXT_FIELDS & fields.keys() or WRITE_WORDS & {word.lower() for word in words}:
        content = "\n".join(texts(given))
        requests += [
            ("write", {"path": value, "content": content})
            for field, value in fields.items()
            if PATH_FIELD.fullmatch(field) and isinstance(value, str) and value
        ]
    return requests


def judge_tool(event: dict) -> dict:
    given = event.get("tool_input")
    if not isinstance(given, dict):
        raise ValueError("the event has no 'tool_input'")
    name, cwd = text_field(event, "tool_name"), text_field(event, "cwd")
    if not cwd:
        raise ValueError("the event has an empty 'cwd'")
    result = judge_agents(event) if name in AGENT_TOOLS else {"decision": "allow"}
    if result["decision"] == "deny":
        return result
    for tool, values in tool_requests(name, given):
        request = {"event": "pre_tool", "tool": tool, "cwd": cwd, "input": values}
        reply = check(request)
        if reply["decision"] == "deny":
            return reply
        if reply["decision"] == "ask":
            result = reply
    return result


# The provider and the model of a session


def provider() -> str:
    """Where Claude Code sends the conversation, as its environment shows it.

    An address outside the hosts of a provider is a gateway, so the name is that host.
    """

    chosen = [row for row in PROVIDERS if is_on(row[1])]
    names = []
    for name, _, address, own_hosts in chosen or [DIRECT]:
        url = os.environ.get(address, "").strip()
        host = urlsplit(url).hostname or ""
        if url and not host:
            raise ValueError(f"{address} holds no host name")
        names.append(host if host and not f".{host}".endswith(own_hosts) else name)
    return "+".join(names)


def models_differ(name: str) -> bool:
    """Do the lists hold single models of this provider?"""

    return any(entry.startswith(f"{name}/") for variable in LISTS for entry in entries(variable))


def bare(model: str) -> str:
    """A model ID without "[1m]", which only selects a larger context window."""

    return re.sub(r"\[\w+\]$", "", model.strip())


def forked_from(transcript: Path) -> str | None:
    """The session that a branch copies: "" for none, and None when nobody can say."""

    if not transcript.exists():
        return None
    with transcript.open(encoding="utf-8") as rows:
        for row in rows:
            source = json.loads(row).get("forkedFrom") if '"forkedFrom"' in row else None
            if source:
                return source["sessionId"]
    return ""


class Session:
    """One session, and what Claude Code said about it in earlier events.

    A prompt event has no model and does not say where a fork comes from, so the hook
    keeps both from the events that have them.
    """

    def __init__(self, event: dict) -> None:
        self.name = text_field(event, "session_id")
        if not re.fullmatch(r"[\w-]+", self.name):
            raise ValueError("the event has no usable 'session_id'")
        #: Claude Code starts the hook itself, so the parent is one Claude Code process.
        self.process = f"{self.name}@{os.getppid()}"
        self.data = Path(os.environ["CLAUDE_PLUGIN_DATA"])
        self.transcript = Path(text_field(event, "transcript_path"))

    def keep(self, folder: str, value: str, name: str = "") -> None:
        file = self.data / folder / (name or self.name)
        file.parent.mkdir(parents=True, exist_ok=True)
        scratch = file.with_name(f"{file.name}.{os.getpid()}")
        scratch.write_text(value, encoding="utf-8")
        scratch.replace(file)

    def kept(self, folder: str, name: str = "") -> str | None:
        file = self.data / folder / (name or self.name)
        return file.read_text(encoding="utf-8") if file.exists() else None

    def name_model(self, model: str) -> None:
        """Keep the model for this process, and for one that resumes the session later.

        Two terminals can have the same session open, each with its own model.
        """

        self.keep("models", model, self.process)
        if model:
            self.keep("models", model)

    def model(self) -> str:
        return self.kept("models", self.process) or self.kept("models") or ""

    def begin(self, source: object) -> None:
        """Keep the sessions that this one comes from, the nearest first.

        ``/branch`` writes its source into the new transcript. The other ways to fork
        name none. The list ends with None when the session can hold messages that no
        event told the hook about.
        """

        # An empty name stands for a turn that ended before an event named its model.
        cut_off = source == "resume" and self.kept("models") == ""
        if self.kept("sources") is not None and not cut_off:
            return
        nearest = forked_from(self.transcript)
        is_old = source not in ("startup", "clear", "fork")  # from before the plugin
        sources: list[str | None] = [self.name] if is_old else []
        is_known = not is_old and (source != "fork" or bool(nearest))
        while nearest and nearest not in sources:
            sources.append(nearest)
            known = self.kept("sources", nearest)
            if known is not None:
                sources += json.loads(known)
                break
            nearest = forked_from(self.transcript.with_name(f"{nearest}.jsonl"))
            is_known = is_known and nearest is not None
        self.keep("sources", json.dumps(sources if is_known else [*sources, None]))

    def judge(self, model: str, kind: str = "primary", *, is_agent: bool = False) -> dict:
        """May this conversation go to this model?"""

        # Without a start event, nobody can say what the session holds.
        sources = json.loads(self.kept("sources") or "[null]")
        if not model and models_differ(provider()):
            if is_agent or sources or self.kept("sides") is not None:
                return {
                    "decision": "deny",
                    "rules": [RULE],
                    "reason": "Claude Code has not named the model that gets the messages of this "
                    "session, and your lists put the models of this provider on different sides. "
                    "Choose another model with /model, or start a new session. To copy a session, "
                    "use /branch in it.",
                }
            # A new session. The next event that names the model decides the side. Fail now if
            # that event could not record the name.
            self.keep("models", "")
            return {"decision": "allow"}
        result = self.ask(model, kind, sources)
        if result["decision"] == "allow" and self.kept("sides") is None:
            self.keep("sides", "recorded")
        return result

    def ask(self, model: str, kind: str, sources: list) -> dict:
        chosen = {"providerID": provider(), "id": bare(model)}
        values = {"session_id": self.name, "model": chosen, "kind": kind}

        def answer_for(origin: list) -> dict:
            given = {**values, "source_session_ids": origin}
            return check({"event": "model.request", "tool": "model", "input": given})

        if None in sources and not any(entries(LISTS[0])):
            # No model is listed as zero-retention, so only an older session can be private.
            # The source is one of the sessions that still have a transcript. If the policy
            # knows none of them as private, there is nothing to protect.
            projects = self.transcript.parent.parent
            others = [file.stem for file in projects.glob("*/*.jsonl") if file.stem != self.name]
            named = [source for source in sources if source]
            if others or self.name in named:
                result = answer_for(named + others)
                if result["decision"] == "allow":
                    return result
        return answer_for(sources)


def judge_agents(event: dict) -> dict:
    """May this session start agents? They work on its messages, on a model of their own."""

    name = provider()
    if not models_differ(name):
        return {"decision": "allow"}
    session = Session(event)
    result = session.judge(text_field(event, "model"))
    if result["decision"] == "deny":
        return result
    # This variable gives every agent one model. Only a full ID is sure: an alias can move.
    forced = bare(os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL", "").lower())
    if is_on("CLAUDE_CODE_SUBAGENT_MODEL_FORCE") and f"{name}/{forced}" in entries(LISTS[0]):
        model = forced
    else:
        # The worst case: a model that is listed as retaining, or one that is on no list.
        retaining = [entry for entry in entries(LISTS[1]) if entry.startswith(f"{name}/")]
        model = retaining[0].removeprefix(f"{name}/") if retaining else ""
    result = session.ask(model, "subagent", json.loads(session.kept("sources") or "[null]"))
    if result["decision"] == "deny":
        result["reason"] = (
            "This session is zero-retention, and Claude Code does not say which model "
            f"{event['tool_name']} gives to an agent. To use it, set CLAUDE_CODE_SUBAGENT_MODEL "
            f"to a full model ID that {LISTS[0]} lists as {name}/MODEL, set "
            "CLAUDE_CODE_SUBAGENT_MODEL_FORCE to 1, and restart Claude Code."
        )
    return result


def judge_session(event: dict, kind: str) -> dict:
    session = Session(event)
    if kind == "UserPromptSubmit":
        return session.judge(session.model())
    if kind == "PreCompact":
        return session.judge(session.model(), "compaction")
    if kind == "PreModelSwitch":
        after = text_field(event, "to_model")
        if not session.transcript.exists():
            return {"decision": "allow"}  # nothing was sent yet
        # An interrupted first turn left no record, but its prompt went to the old model.
        session.judge(text_field(event, "from_model"))
        return session.judge(after)
    model = event.get("to_model" if kind == "PostModelSwitch" else "model") or ""
    if event.get("agent_id"):
        return session.judge(model, is_agent=True)
    if kind == "SessionStart":
        session.begin(event.get("source"))
    if model or kind == "SessionStart":
        session.name_model(model)
    if kind == "PostModelSwitch" or (
        kind == "SessionStart" and event.get("source") not in ("resume", "fork")
    ):
        return {"decision": "allow"}
    return session.judge(model or session.model())


def answer(kind: str, result: dict) -> dict:
    """The decision in the form that the event accepts."""

    reason = result.get("reason", "")
    if result.get("rules"):
        reason = f"agent-guard [{', '.join(result['rules'])}]: {reason}"
    if kind in TOOL_EVENTS or kind == "PreModelSwitch":
        decision = {
            "hookEventName": kind,
            "permissionDecision": result["decision"],
            "permissionDecisionReason": reason,
        }
        return {"hookSpecificOutput": decision}
    if kind == "Stop":
        return {"systemMessage": f"This turn already went to the model. {reason}"}
    if kind == "SessionStart":
        warning = "Do not use /btw or /recap in this session: they are not checked."
        return {"systemMessage": f"{warning} {reason}"}
    return {"decision": "block", "reason": reason}


def main() -> int:
    kind = ""
    try:
        if sys.version_info < (3, 11):  # noqa: UP036
            raise RuntimeError(
                f"{sys.executable} is Python {sys.version.split()[0]}. Set the 'python' option "
                "of this plugin to Python 3.11 or later"
            )
        event = json.load(sys.stdin.buffer)
        if not isinstance(event, dict):
            raise ValueError("the event is not a JSON object")
        kind = text_field(event, "hook_event_name")
        if kind in TOOL_EVENTS:
            result = judge_tool(event)
        elif kind in REQUEST_EVENTS | REPORT_EVENTS:
            result = judge_session(event, kind)
        else:
            raise ValueError(f"unknown event {kind!r}")
        if result["decision"] != "allow":
            print(json.dumps(answer(kind, result)))
        return 0
    except Exception as error:
        reason = f"agent-guard gave no decision: {type(error).__name__}: {error}"
        print(reason, file=sys.stderr)
        if kind in REPORT_EVENTS:
            return 1
        # Without this text, Claude Code can take the exit code for a script that is missing.
        print(json.dumps(answer(kind, {"decision": "deny", "reason": reason})))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

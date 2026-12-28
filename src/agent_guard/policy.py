"""Portable rules that do not depend on a particular coding-agent harness."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from urllib.parse import unquote

from .protocol import FILE_TOOLS, Decision, Request, Result
from .publication import human_pr_voice_approval
from .retention import one_retention_boundary_per_session
from .shell import SHELLS, Command, ShellSyntaxError, program_name, read_commands
from .writes import INTERPRETER, interpreter_code, places, script_name, written_files

Rule = Callable[[Request], Result | None]

_APPROVAL_PROGRAM = re.compile(r"[\w:-]*approve(?:\.(?:sh|py|js|rb))?", re.IGNORECASE)
_APPROVAL_ROUTE = re.compile(
    r"(?<![\w.-])(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1\])\.?"
    r"(?::[^/\s'\"]*)?/+(?:approve|deny)\b",
    re.IGNORECASE,
)
#: Program text that starts another program, and an approval program named in a string.
_STARTS_PROGRAM = re.compile(r"subprocess|popen|exec|spawn|\bsystem\b", re.IGNORECASE)
_APPROVAL_IN_CODE = re.compile(
    r"""['"`](?:[\w.~/-]*/)?[\w:-]*[-:]approve(?:\.(?:sh|py|js|rb))?(?=['"`\s])""", re.IGNORECASE
)
#: Programs that only search or print text, so an approval route in it is data.
_TEXT_PROGRAMS = frozenset({"echo", "git", "grep", "printf", "rg", "egrep", "fgrep"})
_APPROVAL_MARKER = re.compile(r"\.(?:approved|granted|denied)$", re.IGNORECASE)
#: A file named "approval" holds state with one of these suffixes. Prose and code do not.
_STATE_SUFFIXES = frozenset({"", ".json", ".yaml", ".yml", ".toml", ".ini", ".env", ".txt"})
#: Used only for a command that is not complete shell syntax.
_UNPARSED_APPROVAL = re.compile(
    r"(?:^|[;&|(`]\s*|\b(?:then|do)\s+)\s*[\"']?(?:[\w./~-]+/)?[\w:-]*approve\b(?!-)",
    re.IGNORECASE | re.MULTILINE,
)
_UNPARSED_MARKER = re.compile(
    r"(?:>|\b(?:cp|ln|mv|tee|touch)\s)[^\n;|&]*\.(?:approved|granted|denied)\b", re.IGNORECASE
)
_UNPARSED_MEMORY = re.compile(
    r"\.claude/(?:projects/[^/\s]+/)?memory/|\.codex/memor(?:y|ies)/"
    r"|\b(?:claude|claude\.local|agents|gemini)\.md\b",
    re.IGNORECASE,
)
_UNPARSED_TEMPORARY_WRITE = re.compile(
    r"(?:>[|&!]?|\s(?:-\w*[oO]|--output(?:-document)?)(?:=|\s))\s*[\"']?"
    r"(?:(?:/private)?/tmp/|\$\{?(?:TMPDIR|TMP|TEMP)\b)"
)

_TEMPORARY = re.compile(
    # macOS keeps the temporary directory of each user in the "T" directory below.
    # /var/folders itself holds other state, so only that directory counts. The usual
    # macOS disk does not tell upper case from lower case.
    r"(?i:(?:/private)?(?:/tmp|/var/folders/[^/]+/[^/]+/T))(?:/|$)"
    r"|\$(?:TMPDIR|TMP|TEMP)(?:/|$)"
    r"|\$\{(?:TMPDIR|TMP|TEMP)\b[^}]*\}"
    r"|\$\{\w+:?[-=](?i:(?:/private)?/tmp)(?:/[^}]*)?\}"
    r"|\$\(mktemp(?:\s+-[dqu]+)*\)"
)
_PATCH_PATH = re.compile(
    r"^\*\*\*\s+(?:(?:Add|Update)\s+File|Move\s+to):\s+(.+?)\s*$",
    re.MULTILINE,
)
_DURABLE_MEMORY = re.compile(
    r"(?:^|/)(?:\.claude/(?:projects/[^/]+/)?memory/|\.codex/memor(?:y|ies)/"
    r"|(?:claude|claude\.local|agents|gemini)\.md$)",
    re.IGNORECASE,
)

_CREDENTIAL_SHAPES = (
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{35}"),
    re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_CREDENTIAL_FIELD = re.compile(
    r"""^[\s>*-]*(?:export\s+)?["'`]?[\w.-]*"""
    r"""(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)["'`]?\s*[:=]\s*(?P<value>\S.*)$""",
    re.IGNORECASE | re.MULTILINE,
)
#: Values that name a secret without holding it, and sentences such as "Token: a unit of text".
_NOT_A_CREDENTIAL = re.compile(
    r"""["'`]?(?:<|\$|\*{3}|x{4}|\.{3}|op://|arn:"""
    r"""|(?:replace|change)[_-]?me\b|example\b|redacted\b|null\b|none\b|true\b|false\b"""
    r"""|["'`]?,?$|[A-Za-z]+[,.]?\s+[A-Za-z(])""",
    re.IGNORECASE,
)


def _input_string(request: Request, name: str) -> str:
    value = request.input.get(name, "")
    return value if isinstance(value, str) else ""


def _shell_commands(request: Request) -> list[Command] | None:
    """The programs in a shell request, or None when the text cannot be read."""

    if request.tool != "shell":
        return []
    try:
        return read_commands(_input_string(request, "command"))
    except ShellSyntaxError:
        return None


def _file_tool_paths(request: Request) -> tuple[str, ...]:
    """The destinations of a write, an edit or a patch."""

    if request.tool not in FILE_TOOLS:
        return ()
    patched = _PATCH_PATH.findall(_input_string(request, "patch_text"))
    named = (_input_string(request, "path"), *patched)
    return tuple(place for path in named if path for place in places(path, request.cwd))


def _shell_paths(request: Request, command: Command) -> list[str]:
    return [place for path in written_files(command) for place in places(path, request.cwd)]


def _file_tool_text(request: Request) -> str:
    """The new text of a write, an edit or a patch."""

    # Only the lines that a patch adds: taking a credential out of memory is welcome.
    patch_lines = _input_string(request, "patch_text").splitlines()
    added = [line[1:] for line in patch_lines if line.startswith("+")]
    return "\n".join((_input_string(request, "content"), *added))


def _grants_approval(command: Command) -> bool:
    if not command.words:
        return False
    texts = [word.text for word in command.words]
    # "$prefix some-approve": the shell may drop the first word, so look at the next one.
    names = list(command.words[: 2 if command.words[0].dynamic else 1])
    runs_script = command.program in SHELLS or command.program in {"source", "."}
    if runs_script or INTERPRETER.fullmatch(command.program):
        script = script_name(command)
        names += [script] if script else []
    if any(_APPROVAL_PROGRAM.fullmatch(program_name(word)) for word in names):
        return True
    if (command.program == "agent-guard" or "agent_guard.cli" in texts) and any(
        text.startswith("approve") for text in texts[1:]
    ):
        return True
    if command.program in _TEXT_PROGRAMS or command.program in SHELLS:
        return False
    code = interpreter_code(command)
    if _STARTS_PROGRAM.search(code) and _APPROVAL_IN_CODE.search(code):
        return True
    settings = command.stdin.text if command.program == "curl" and command.stdin else ""
    # A server reads "/./" as "/" and "%61" as "a".
    plain = (unquote(text).replace("/./", "/") for text in (*texts, code, settings))
    return any(_APPROVAL_ROUTE.search(text) for text in plain)


def no_self_approval(request: Request) -> Result | None:
    """An agent may request a gate, but never grant or deny it itself."""

    commands = _shell_commands(request)
    if commands is None:
        text = _input_string(request, "command")
        patterns = (_UNPARSED_APPROVAL, _APPROVAL_ROUTE, _UNPARSED_MARKER)
        granted = any(pattern.search(text) for pattern in patterns)
        commands = []
    else:
        granted = any(_grants_approval(command) for command in commands)
    if granted:
        return Result(
            Decision.DENY,
            "Agents cannot approve or deny their own gated actions.",
            ("no-self-approval",),
        )

    # A directory can have "approval" in its name, so mkdir writes no state.
    paths = [(path, True) for path in _file_tool_paths(request)]
    for command in commands:
        paths += [(path, command.program != "mkdir") for path in _shell_paths(request, command)]
    text = _file_tool_text(request) + _input_string(request, "command")
    approves = "approved" in text.lower()
    for path, is_file in paths:
        name = posixpath.basename(path).lower()
        holds_state = "approval" in name and posixpath.splitext(name)[1] in _STATE_SUFFIXES
        if _APPROVAL_MARKER.search(name) or (approves and is_file and holds_state):
            return Result(
                Decision.DENY,
                "Agents cannot write an approval marker for their own action.",
                ("no-self-approval",),
            )
    return None


def no_ephemeral_artifacts(request: Request) -> Result | None:
    """Keep authored artifacts in an intentional project location."""

    commands = _shell_commands(request)
    if commands is None:
        temporary = bool(_UNPARSED_TEMPORARY_WRITE.search(_input_string(request, "command")))
    else:
        paths = [path for command in commands for path in _shell_paths(request, command)]
        paths += _file_tool_paths(request)
        temporary = any(_TEMPORARY.match(path) for path in paths)
    if not temporary:
        return None
    return Result(
        Decision.DENY,
        "Do not write agent artifacts to a temporary directory. Use a project location.",
        ("no-ephemeral-artifacts",),
    )


def _holds_credential(content: str) -> bool:
    if any(pattern.search(content) for pattern in _CREDENTIAL_SHAPES):
        return True
    fields = _CREDENTIAL_FIELD.finditer(content)
    return any(not _NOT_A_CREDENTIAL.match(field["value"]) for field in fields)


def no_secret_to_durable_memory(request: Request) -> Result | None:
    """Prevent credentials from becoming long-lived agent context."""

    paths = list(_file_tool_paths(request))
    command_text = _input_string(request, "command")
    content = _file_tool_text(request)
    commands = _shell_commands(request)
    for command in commands or []:
        paths += _shell_paths(request, command)
        words = [word.text for word in command.arguments]
        # "echo password: x" prints one line, and "printf 'a\\npassword: x'" prints two.
        printed = "\n".join((*words, " ".join(words))).replace("\\n", "\n")
        content += f"\n{printed}\n{command.stdin.text if command.stdin else ''}"
    reaches_memory = any(_DURABLE_MEMORY.search(path) for path in paths)
    if commands is None:
        reaches_memory = bool(_UNPARSED_MEMORY.search(command_text))
    if reaches_memory:
        content += f"\n{command_text}"
    else:
        return None
    if not _holds_credential(content):
        return None
    return Result(
        Decision.DENY,
        "Credential-shaped content must not be written to durable agent memory.",
        ("no-secret-to-durable-memory",),
    )


#: Every rule by its public name, in the order that results report them.
RULES: dict[str, Rule] = {
    "no-self-approval": no_self_approval,
    "human-pr-voice-approval": human_pr_voice_approval,
    "no-ephemeral-artifacts": no_ephemeral_artifacts,
    "no-secret-to-durable-memory": no_secret_to_durable_memory,
    "one-retention-boundary-per-session": one_retention_boundary_per_session,
}


def evaluate(request: Request) -> Result:
    """Evaluate every rule. The most restrictive result wins deterministically."""

    findings = [result for rule in RULES.values() if (result := rule(request)) is not None]
    if not findings:
        return Result(Decision.ALLOW)

    priority = {Decision.ALLOW: 0, Decision.ASK: 1, Decision.DENY: 2}
    decision = max((finding.decision for finding in findings), key=priority.__getitem__)
    selected = [finding for finding in findings if finding.decision == decision]
    return Result(
        decision=decision,
        reason=" ".join(finding.reason for finding in selected),
        rules=tuple(rule for finding in selected for rule in finding.rules),
    )

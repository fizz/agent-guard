"""A human reads the exact pull-request prose before it is published.

Many forges keep a pull request for good after it is opened, so its title and body
need a reader first. This rule covers ``gh pr create``, ``gh pr edit``, and ``gh api``
or curl commands that write to a GitHub, GitLab or Bitbucket pull-request endpoint.
It returns ``ask`` with the exact text, or ``deny`` when it cannot read the text.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from .protocol import Decision, Request, Result
from .shell import Command, ShellSyntaxError, Word, read_commands, resolve
from .writes import places, written_files

RULE = "human-pr-voice-approval"

_FORGE_URL = re.compile(
    r"(?P<host>[^/\s]*)(?:/api/v\d)?/repos/(?P<github>[^/\s]+)/[^/\s]+/pulls\b"
    r"|api\.bitbucket\.org/2\.0/repositories/(?P<bitbucket>[^/\s]+)/[^/\s]+/pullrequests\b"
    r"|/api/v4/projects/(?:(?P<gitlab>[^/\s%]+)%2F)?[^/\s]+/merge_requests\b",
    re.IGNORECASE,
)
#: The endpoint of ``gh api`` that creates or edits a pull request.
_API_PULLS = re.compile(
    r"(?:https?://[^/]+/)?/?(?:api/v3/)?repos/(?P<owner>[^/]+)/[^/]+/pulls(?:/\d+)?/?(?:\?.*)?",
    re.IGNORECASE,
)
#: A GraphQL text that starts as a read. A variable inside it only fills in a value.
_GRAPHQL_READ = re.compile(r"\s*(?:query\b|\{)")
_GRAPHQL_WRITE = re.compile(r"\b(?:create|update)PullRequest\b")
#: Used only for a command that is not complete shell syntax.
_UNPARSED_WRITE = re.compile(
    r"\bgh\b[^\n;|&]*\bpr\s+(?:create|new|edit)\b|\bgh\s+api\b[^\n;|&]*/pulls\b|"
    + _GRAPHQL_WRITE.pattern + "|" + _FORGE_URL.pattern,
    re.IGNORECASE,
)  # fmt: skip

_TITLE = frozenset({"-t", "--title"})
_BODY = frozenset({"-b", "--body"})
_BODY_FILE = frozenset({"-F", "--body-file"})
_REPOSITORY = frozenset({"-R", "--repo"})
_GH_VALUED = (
    _TITLE | _BODY | _BODY_FILE | _REPOSITORY
    | frozenset("-B --base -H --head -a --assignee -l --label -m --milestone".split())
    | frozenset("-p --project -r --reviewer -T --template --recover".split())
    | frozenset("--add-assignee --add-label --add-project --add-reviewer".split())
    | frozenset("--remove-assignee --remove-label --remove-project --remove-reviewer".split())
)  # fmt: skip
_FIELD = frozenset({"-f", "--raw-field", "-F", "--field"})
_METHOD = frozenset({"-X", "--method"})
_API_VALUED = (
    _FIELD | _METHOD
    | frozenset("-H --header --input -q --jq -t --template -p --preview --cache --hostname".split())
)  # fmt: skip
_DATA = frozenset({"-d", "--data", "--data-ascii", "--data-binary", "--data-raw", "--json"})
_OPAQUE_DATA = frozenset("-F --form --data-urlencode -T --upload-file -K --config".split())
_CURL_VALUED = (
    _DATA | _OPAQUE_DATA
    | frozenset("-A -b -c -C -D -e -E -H -m -o -P -Q -r -t -u -U -w -x -X -y -Y -z".split())
    | frozenset("--header --output --request --url --user --user-agent".split())
)  # fmt: skip
_CURL_FLAGS = "#0123456789aBfgGhiIjJklLMnNOpqRsSvVZ"
#: GitHub and GitLab each ignore the key of the other, so a payload keeps both apart.
_PROSE_KEYS = ("title", "body", "description")


class _Unreadable(Exception):
    """Prose is present, but this policy cannot see the exact text."""


def _literal(word: Word | None) -> str:
    if word is None or word.dynamic:
        raise _Unreadable
    return word.text


def _options(
    arguments: Sequence[Word], valued: frozenset[str], flags: str
) -> list[tuple[str, Word | None]]:
    """(name, value) for each option. A positional argument has the name "".

    ``flags`` holds the short options without a value, which can share one dash.
    """

    found: list[tuple[str, Word | None]] = []
    waiting = list(arguments)
    while waiting:
        word = waiting.pop(0)
        name, equals, value = word.text.partition("=")
        if word.text.startswith("--"):
            if equals:
                found.append((name, Word(value, word.dynamic)))
            else:
                found.append((name, waiting.pop(0) if name in valued and waiting else None))
        elif len(word.text) > 1 and word.text.startswith("-"):
            letters = word.text[1:]
            while letters[:1] and letters[0] in flags:
                found.append((f"-{letters[0]}", None))
                letters = letters[1:]
            if not letters:
                continue
            short, value = f"-{letters[0]}", letters[1:].removeprefix("=")
            if short in valued and value:
                found.append((short, Word(value, word.dynamic)))
            else:
                found.append((short, waiting.pop(0) if short in valued and waiting else None))
        else:
            found.append(("", word))
    return found


def _file_text(name: str, command: Command, start: str, written: Sequence[str]) -> str:
    """The text of a file that the command publishes, if it is on disk and settled."""

    if name == "-" or command.cwd is None:
        raise _Unreadable
    actual = places(resolve(name, command.cwd), start)[-1]
    if actual in written:
        raise _Unreadable  # an earlier part of this command changes the file
    try:
        return Path(actual).read_text("utf-8")
    except (OSError, ValueError) as error:
        raise _Unreadable from error


def _gh_prose(
    options: Sequence[tuple[str, Word | None]],
    creates: bool,
    command: Command,
    start: str,
    written: Sequence[str],
) -> dict[str, str]:
    fields: dict[str, str] = {}
    for name, value in options:
        if name in _TITLE:
            fields["title"] = _literal(value)
        elif name in _BODY:
            fields["body"] = _literal(value)
        elif name in _BODY_FILE:
            fields["body"] = _file_text(_literal(value), command, start, written)
    names = {name for name, _ in options}
    if names & _BODY and names & _BODY_FILE:
        raise _Unreadable  # gh publishes only one of the two
    if names & {"-T", "--template", "--recover"} and "body" not in fields:
        raise _Unreadable
    fills = any(name.startswith("--fill") for name in names) or "-f" in names
    if creates and (not fields or (fills and len(fields) < 2)):
        raise _Unreadable  # gh would take the text from commits, a template or an editor
    return {name: text for name, text in fields.items() if text.strip()}


def _json_prose(text: str) -> dict[str, str]:
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError) as error:
        raise _Unreadable from error
    if not isinstance(payload, dict):
        raise _Unreadable
    if _GRAPHQL_WRITE.search(text):
        raise _Unreadable
    prose = {key: payload.get(key) for key in _PROSE_KEYS}
    return {key: text for key, text in prose.items() if isinstance(text, str) and text.strip()}


def _api_prose(
    command: Command, personal: str, start: str, written: Sequence[str]
) -> dict[str, str] | None:
    """The prose of a ``gh api`` request, or None when it writes no pull request."""

    options = _options(command.arguments, _API_VALUED, "ih")
    endpoints = [value for name, value in options if not name and value][1:2]
    endpoint = endpoints[0].text if endpoints else ""
    is_graphql = endpoint.strip("/") == "graphql"
    pulls = _API_PULLS.fullmatch(endpoint)
    if not is_graphql and not pulls:
        return None
    if personal and pulls and "://" not in endpoint and "--hostname" not in dict(options):
        # gh replaces "{owner}" with the owner of the checkout.
        own = pulls["owner"].lower()
        targets = _targets(None, command, start) if own.startswith(("{", ":")) else {own}
        if targets == {personal}:
            return None
    fields = [(name, value) for name, value in options if name in _FIELD]
    inputs = [value for name, value in options if name == "--input"]
    methods = [value for name, value in options if name in _METHOD]
    method = methods[-1].text.upper() if methods and methods[-1] else ""
    if method == "GET" or not (fields or inputs):
        return None
    prose: dict[str, str] = {}
    for name, value in fields:
        key, _, text = (value.text if value else "").partition("=")
        if key not in _PROSE_KEYS and not (is_graphql and key == "query"):
            if value is not None and value.dynamic and "$" in key:
                raise _Unreadable  # the key itself is unknown
            continue
        if not (is_graphql and _GRAPHQL_READ.match(text)):
            text = _literal(value).partition("=")[2]
        if name in {"-F", "--field"} and text.startswith("@"):
            text = _file_text(text[1:], command, start, written)
        if is_graphql and _GRAPHQL_WRITE.search(text):
            raise _Unreadable  # the prose can be in any part of a GraphQL request
        if not is_graphql and text.strip():
            prose[key] = text
    for value in inputs:
        prose |= _json_prose(_file_text(_literal(value), command, start, written))
    return None if is_graphql else prose


def _payload_prose(
    options: Sequence[tuple[str, Word | None]],
    command: Command,
    start: str,
    written: Sequence[str],
) -> dict[str, str]:
    fields: dict[str, str] = {}
    for name, value in options:
        if name in _OPAQUE_DATA:
            raise _Unreadable
        if name not in _DATA:
            continue
        text = _literal(value)
        if text.startswith("@") and name != "--data-raw":
            text = _file_text(text[1:], command, start, written)
        fields |= _json_prose(text)
    return fields


def _owner_of(repository: str) -> str:
    """The owner in OWNER/REPO, HOST/OWNER/REPO, or a clone URL, in lower case."""

    trimmed = re.sub(r"^\w+://|/+$|\.git/*$", "", repository.strip())
    parts = [part for part in re.split(r"[/:]", trimmed) if part]
    return parts[-2].lower() if len(parts) >= 2 else ""


def _remote_owners(directory: Path) -> set[str]:
    try:
        listed = subprocess.run(
            ["git", "-C", str(directory), "remote", "-v"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    rows = [line.split() for line in listed.stdout.splitlines()]
    return {_owner_of(row[1]) for row in rows if len(row) >= 2}


def _targets(repository: Word | None, command: Command, start: str) -> set[str]:
    """Every owner that a gh command could publish to.

    Without an explicit repository, gh may choose the upstream of a fork, so each
    remote of the checkout counts.
    """

    if repository is not None:
        return set() if repository.dynamic else {_owner_of(repository.text)}
    if command.cwd is None or not (command.cwd or start):
        return set()  # unknown
    owners = _remote_owners(Path(start) / Path(command.cwd).expanduser())
    # GH_REPO can also be a shell variable that gh never sees, so it only adds an owner.
    named = command.environment.get("GH_REPO") or os.environ.get("GH_REPO")
    return owners | {_owner_of(named)} if named and owners else owners


def _review(command: Command, start: str, written: Sequence[str]) -> dict[str, str] | None:
    """The prose that a command publishes. Raises _Unreadable when it is hidden."""

    personal = os.environ.get("AGENT_GUARD_PERSONAL_GITHUB_OWNER", "").strip().lower()
    if command.program == "gh":
        options = _options(command.arguments, _GH_VALUED, "defhw")
        verbs = [value.text for name, value in options if not name and value][:2]
        if verbs[:1] == ["api"]:
            return _api_prose(command, personal, start, written)
        asks_for_help = any(name in {"-h", "--help"} for name, _ in options)
        if verbs[:1] != ["pr"] or verbs[1:] not in (["create"], ["new"], ["edit"]) or asks_for_help:
            return None
        repositories = [value for name, value in options if name in _REPOSITORY]
        if personal:
            repository = repositories[-1] if repositories else None
            if _targets(repository, command, start) == {personal}:
                return None
        return _gh_prose(options, verbs[1] != "edit", command, start, written)
    urls = [match for word in command.arguments for match in _FORGE_URL.finditer(word.text)]
    if not urls or command.program != "curl":
        return None
    owners = {url["github"].lower() if url["host"] == "api.github.com" else "" for url in urls}
    if personal and owners == {personal}:
        return None
    options = _options(command.arguments, _CURL_VALUED, _CURL_FLAGS)
    return _payload_prose(options, command, start, written)


def human_pr_voice_approval(request: Request) -> Result | None:
    """Show a human the exact title and body, or refuse when they cannot be read."""

    text = request.input.get("command", "")
    if request.tool != "shell" or not isinstance(text, str):
        return None
    drafts: list[dict[str, str]] = []
    try:
        written: list[str] = []
        for command in read_commands(text):
            prose = _review(command, request.cwd, written)
            if prose and prose not in drafts:
                drafts.append(prose)
            written += [places(path, request.cwd)[-1] for path in written_files(command)]
    except (_Unreadable, ShellSyntaxError) as error:
        if isinstance(error, ShellSyntaxError) and not _UNPARSED_WRITE.search(text):
            return None
        return Result(
            Decision.DENY,
            "The pull-request text is missing or cannot be read, so nobody can review it. "
            "Give the exact text with --title and --body, or with a --body-file that already "
            "exists. Then a human reviews and publishes it.",
            (RULE,),
        )
    if not drafts:
        return None
    shown = json.dumps(drafts[0] if len(drafts) == 1 else drafts, ensure_ascii=False, indent=2)
    fingerprint = hashlib.sha256(
        json.dumps(drafts, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:12]
    return Result(
        Decision.ASK,
        "A human must review this pull-request text before it is published. "
        f"Draft fingerprint: {fingerprint}. Exact text: {shown}. "
        "Only the human publishes it: by approving this prompt, or by running the command where "
        "the agent shows no prompt.",
        (RULE,),
    )

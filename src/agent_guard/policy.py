"""Portable rules that do not depend on a particular coding-agent harness."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import PurePath

from .protocol import Decision, Request, Result
from .retention import one_retention_boundary_per_session

Rule = Callable[[Request], Result | None]

_SELF_APPROVAL_COMMAND = re.compile(
    r"(?:^|[;&|]\s*|\b(?:then|do)\s+)"
    r"(?:[\w./-]+/)?[\w:-]*approve\b",
    re.IGNORECASE,
)
_LOCAL_APPROVAL_ROUTE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1)(?::\d+)?/(?:approve|deny)/",
    re.IGNORECASE,
)
_CREDENTIAL_SHAPES = (
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"(?im)^\s*(?:password|secret|token|api[_-]?key)\s*[:=]\s*\S+"),
)
_MACOS_PROCESS_TMP = re.compile(r"^/private/var/folders/[^/]+/[^/]+/T(?:/|$)")
_PATCH_PATH = re.compile(
    r"^\*\*\*\s+(?:Add|Update)\s+File:\s+(.+?)\s*$",
    re.MULTILINE,
)


def _input_string(request: Request, name: str) -> str:
    value = request.input.get(name, "")
    return value if isinstance(value, str) else ""


def _no_self_approval(request: Request) -> Result | None:
    """An agent may request a gate, but never grant or deny it itself."""

    command = _input_string(request, "command")
    path = _input_string(request, "path")
    content = _input_string(request, "content")
    if _SELF_APPROVAL_COMMAND.search(command) or _LOCAL_APPROVAL_ROUTE.search(command):
        return Result(
            Decision.DENY,
            "Agents cannot approve or deny their own gated actions.",
            ("no-self-approval",),
        )
    if "approval" in PurePath(path).name.lower() and "approved" in content.lower():
        return Result(
            Decision.DENY,
            "Agents cannot write an approval marker for their own action.",
            ("no-self-approval",),
        )
    return None


def _is_temporary(path: str) -> bool:
    normalized = path.replace("\\", "/")
    return (
        normalized == "/tmp"
        or normalized.startswith("/tmp/")
        or normalized == "/private/tmp"
        or normalized.startswith("/private/tmp/")
        # macOS exposes its process/user-scoped $TMPDIR at this *T leaf*.
        # /private/var itself is broad mutable OS state, not all temporary.
        or bool(_MACOS_PROCESS_TMP.match(normalized))
    )


def _written_paths(request: Request) -> tuple[str, ...]:
    """Find direct paths and OpenCode apply_patch destinations."""

    path = _input_string(request, "path")
    patch_text = _input_string(request, "patch_text")
    patch_paths = tuple(match.group(1) for match in _PATCH_PATH.finditer(patch_text))
    return tuple(value for value in (path, *patch_paths) if value)


def _no_ephemeral_artifacts(request: Request) -> Result | None:
    """Keep authored artifacts in an intentional project location."""

    if request.tool in {"write", "edit", "patch", "apply_patch"} and any(
        _is_temporary(path) for path in _written_paths(request)
    ):
        return Result(
            Decision.DENY,
            "Do not write agent artifacts to /tmp; use a project or approved artifact path.",
            ("no-ephemeral-artifacts",),
        )
    return None


def _is_durable_memory_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    return "/.claude/memory/" in normalized or "/.codex/memory/" in normalized


def _no_secret_to_durable_memory(request: Request) -> Result | None:
    """Prevent credentials from becoming long-lived agent context."""

    content = _input_string(request, "content") + _input_string(request, "patch_text")
    if request.tool not in {"write", "edit", "patch", "apply_patch"} or not any(
        _is_durable_memory_path(path) for path in _written_paths(request)
    ):
        return None
    if any(pattern.search(content) for pattern in _CREDENTIAL_SHAPES):
        return Result(
            Decision.DENY,
            "Credential-shaped content must not be written to durable agent memory.",
            ("no-secret-to-durable-memory",),
        )
    return None


RULES: tuple[Rule, ...] = (
    _no_self_approval,
    _no_ephemeral_artifacts,
    _no_secret_to_durable_memory,
    one_retention_boundary_per_session,
)


def evaluate(request: Request) -> Result:
    """Evaluate every rule. The most restrictive result wins deterministically."""

    findings = [result for rule in RULES if (result := rule(request)) is not None]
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


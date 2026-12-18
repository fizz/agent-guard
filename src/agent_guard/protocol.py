"""The deliberately boring wire contract shared by harness adapters."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

#: An agent is about to use a tool.
PRE_TOOL_EVENT = "pre_tool"
#: A harness is about to send the conversation to a model.
MODEL_REQUEST_EVENT = "model.request"
EVENTS = frozenset({PRE_TOOL_EVENT, MODEL_REQUEST_EVENT})

#: The tools that write files, by the names that an adapter must use.
FILE_TOOLS = frozenset({"write", "edit", "patch", "apply_patch"})
_PATCH_HEADER = re.compile(r"^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s+\S", re.MULTILINE)


class Decision(StrEnum):
    """A policy result, ordered from least to most restrictive."""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


def _check_tool_input(tool: str, values: Mapping[str, Any]) -> None:
    """Refuse a tool call that no rule could read.

    A harness can rename a field in an update. The adapter then sends nothing in its
    place, and without this check every rule would see harmless work.
    """

    for name in ("command", "path", "content", "patch_text"):
        if not isinstance(values.get(name) or "", str):
            raise ValueError(f"request field 'input.{name}' must be a string")
    if tool == "shell" and not (values.get("command") or "").strip():
        raise ValueError("a shell request needs its text in 'input.command'")
    if tool in FILE_TOOLS and not values.get("path"):
        patch = values.get("patch_text")
        if not patch:
            raise ValueError(f"a {tool} request needs 'input.path' or 'input.patch_text'")
        if not _PATCH_HEADER.search(patch):
            raise ValueError("'input.patch_text' names no file in the '*** Begin Patch' format")


@dataclass(frozen=True)
class Request:
    """A normalized event from a harness adapter, before the harness acts on it."""

    version: int
    harness: str
    event: str
    tool: str
    cwd: str = ""
    input: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Request:
        required = ("version", "harness", "event", "tool")
        missing = [name for name in required if name not in value]
        if missing:
            joined = ", ".join(missing)
            raise ValueError(f"request is missing required field(s): {joined}")
        if value["version"] != 1:
            raise ValueError(f"unsupported protocol version: {value['version']!r}")
        for name in required[1:]:
            if not isinstance(value[name], str) or not value[name]:
                raise ValueError(f"request field {name!r} must be a non-empty string")
        if value["event"] not in EVENTS:
            # A misspelled event would skip the rule it was meant for and look allowed.
            raise ValueError(f"unknown event: {value['event']!r}")
        input_value = value.get("input", {})
        metadata = value.get("metadata", {})
        if not isinstance(input_value, Mapping):
            raise ValueError("request field 'input' must be an object")
        if not isinstance(metadata, Mapping):
            raise ValueError("request field 'metadata' must be an object")
        cwd = value.get("cwd", "")
        if not isinstance(cwd, str):
            raise ValueError("request field 'cwd' must be a string")
        if value["event"] == PRE_TOOL_EVENT:
            _check_tool_input(value["tool"], input_value)
        return cls(
            version=1,
            harness=value["harness"],
            event=value["event"],
            tool=value["tool"],
            cwd=cwd,
            input=input_value,
            metadata=metadata,
        )


@dataclass(frozen=True)
class Result:
    """A serializable policy decision."""

    decision: Decision
    reason: str = ""
    rules: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision.value,
            "reason": self.reason,
            "rules": list(self.rules),
        }

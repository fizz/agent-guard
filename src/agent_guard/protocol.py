"""The deliberately boring wire contract shared by harness adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping


class Decision(StrEnum):
    """A policy result, ordered from least to most restrictive."""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Request:
    """A normalized, pre-tool request emitted by a harness adapter."""

    version: int
    harness: str
    event: str
    tool: str
    cwd: str = ""
    input: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Request":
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
        input_value = value.get("input", {})
        metadata = value.get("metadata", {})
        if not isinstance(input_value, Mapping):
            raise ValueError("request field 'input' must be an object")
        if not isinstance(metadata, Mapping):
            raise ValueError("request field 'metadata' must be an object")
        cwd = value.get("cwd", "")
        if not isinstance(cwd, str):
            raise ValueError("request field 'cwd' must be a string")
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


"""One data-retention boundary per session.

Tool-call rules answer "may this agent do this?". This one answers a different
question: "may this conversation go to this model?". The two cannot be expressed
in terms of each other, because an agent harness sends the whole conversation
with every model request. The disclosure happens with the request itself, so
there is no tool call to intercept and no later point at which refusing helps.

The case that motivates it: an operator works under an agreement that the model
provider retains nothing -- controlled unclassified information, protected health
information under a business associate agreement, anything of that kind. The
harness offers a zero-retention model and a retaining model in the same menu. The
operator starts on the zero-retention model, then switches. Every earlier message
goes to the retaining provider, and no menu can prevent it, because the switch
happens once the session already holds messages.

So the rule is: the first request fixes a session's retention boundary, and every
later request must stay inside it. A session that starts on a retaining provider
keeps using retaining providers. A session that starts zero-retention keeps to
zero-retention providers. To change boundary, start a new session.

Only the conversation sets the boundary. A harness also sends requests of its own, to
name a session or to shorten it, and can pick another model for them. Such a helper
request can come first and holds the same messages, so without a boundary it goes only
to a model that keeps nothing.

A compaction is the exception. When the first message is too long for the model, the
harness shortens it before the conversation starts, and the turn can end there. So a
compaction that a zero-retention model gets sets the boundary to zero-retention.

A fork holds the messages of another session, and a subagent gets its prompt from one.
Both have a session id of their own, so the adapter sends the ids of the sessions that
they come from. If one of those is a zero-retention session, the new one is too. From a
retaining session it takes nothing and chooses for itself: a provider that keeps data
has those messages already. So a retaining session can use a zero-retention subagent.
When the harness cannot look up a source, only a zero-retention model gets the messages,
unless every nearer source is a retaining session.

Inside one session the rule is symmetric on purpose. Zero-retention to retaining is the
disclosure. Retaining to zero-retention discloses nothing, but without it a session that
used both would read as a zero-retention session, so its label would be false.

A provider that nobody has listed is refused. A name does not say whether a provider
keeps data, and a wrong guess in either direction is a disclosure or a false label.

Some providers resell the models of others, and the terms differ per model. So the
operator can list one model as ``provider/model``, and that entry comes before the
entry for its provider.

What this module stores
-----------------------
The boundary has to outlive one evaluation, because the policy core runs as a
subprocess per event: an in-memory record would be created and destroyed inside a
single request. The ledger therefore holds, per session id, the boundary and the
time it was set. It never holds messages, prompts, model output, or any part of
the conversation. The regulated content this rule exists to protect must not pass
through the guard that protects it, so adapters send at most a message count,
never messages.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from .protocol import MODEL_REQUEST_EVENT, Decision, Request, Result

try:
    import fcntl
except ImportError:  # Windows: two processes that start together can lose an entry.
    fcntl = None  # type: ignore[assignment]

RULE = "one-retention-boundary-per-session"

ZERO_RETENTION = "zero-retention"
RETAINING = "retaining"

#: Provider identifiers whose models retain data, as an adapter reports them. The
#: operator's lists below come first, because an operator can have an agreement.
#: The two OpenCode plans offer both kinds of model, so they count as retaining until
#: the operator lists a model: https://opencode.ai/docs/zen/ and https://opencode.ai/docs/go/
DEFAULT_RETAINING_PROVIDERS = frozenset(
    {"openai", "anthropic", "google", "xai", "opencode", "opencode-go"}
)
#: What the operator has checked: comma-separated "provider" or "provider/model" entries.
RETAINING_VARIABLE = "AGENT_GUARD_RETAINING_PROVIDERS"
ZERO_RETENTION_VARIABLE = "AGENT_GUARD_ZERO_RETENTION_PROVIDERS"

#: A retaining session older than this is dropped when the ledger is next written. A
#: zero-retention session never is: without its entry, a session that comes back
#: later could send its messages to a provider that keeps them.
RETAINING_TTL_SECONDS = 30 * 24 * 60 * 60


def _listed(variable: str) -> frozenset[str]:
    names = os.environ.get(variable, "").split(",")
    return frozenset(name.strip().lower() for name in names if name.strip())


def provider_of(value: Any) -> str:
    """The provider from whatever shape an adapter reports a model in."""

    if isinstance(value, Mapping):
        for key in ("providerID", "provider", "providerId"):
            name = value.get(key)
            if isinstance(name, str) and name:
                return name.lower()
        return ""
    if isinstance(value, str) and value:
        # "provider/model" is the common spelling; a bare name is the provider.
        return value.split("/", 1)[0].lower()
    return ""


def model_of(value: Any) -> str:
    """The model without its provider, or "" if the adapter did not report one."""

    if isinstance(value, Mapping):
        for key in ("modelID", "modelId", "id"):
            name = value.get(key)
            if isinstance(name, str) and name:
                return name.lower()
        return ""
    if isinstance(value, str):
        # Only the first slash separates: a gateway's model name can hold more of them.
        return value.partition("/")[2].lower()
    return ""


def _provider_and_model(fields: Mapping[str, Any]) -> tuple[str, str]:
    """Both names, also when an adapter sends the provider in a field of its own."""

    reported = fields.get("model")
    separate = fields.get("provider")
    if not separate:
        return provider_of(reported), model_of(reported)
    provider = provider_of(separate)
    if isinstance(reported, str):
        return provider, reported.lower().removeprefix(f"{provider}/")
    return provider, model_of(reported) or model_of(separate)


def boundary_for(provider: str, model: str = "") -> str | None:
    """The side of the retention boundary that a model is on, or None if nobody said.

    An entry for the model comes before an entry for its provider. Within one level,
    a name in both lists keeps data.
    """

    name = provider.lower()
    entries = [f"{name}/{model.lower()}", name] if model else [name]
    for entry in entries:
        if entry in _listed(RETAINING_VARIABLE):
            return RETAINING
        if entry in _listed(ZERO_RETENTION_VARIABLE):
            return ZERO_RETENTION
    return RETAINING if name in DEFAULT_RETAINING_PROVIDERS else None


def ledger_path() -> Path:
    """Where session boundaries are recorded between subprocess runs."""

    configured = os.environ.get("AGENT_GUARD_STATE_DIR")
    if configured:
        return Path(configured).expanduser() / "sessions.json"
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "agent-guard" / "sessions.json"


class LedgerError(Exception):
    """The ledger exists but cannot be read, or it cannot be written."""


#: The side of a session when the harness could not say where it comes from.
UNKNOWN = "unknown"


def _side(
    sessions: Mapping[str, Mapping[str, Any]], session_id: str, sources: Sequence[Any]
) -> str | None:
    """The recorded side of a session. Without one, ZERO_RETENTION if a source is on that
    side, UNKNOWN if one can be, and None if the session chooses for itself.
    """

    if session_id in sessions:
        return sessions[session_id]["boundary"]
    sides = [
        sessions.get(source, {}).get("boundary") if source and isinstance(source, str) else UNKNOWN
        for source in sources
    ]
    if ZERO_RETENTION in sides:
        return ZERO_RETENTION
    if UNKNOWN not in sides:
        return None
    # The nearest source comes first. When every source before the unknown one is on the
    # retaining side, a provider that keeps data already has all of these messages.
    return None if set(sides[: sides.index(UNKNOWN)]) == {RETAINING} else UNKNOWN


def _is_entry(value: Any) -> bool:
    if not isinstance(value, Mapping) or value.get("boundary") not in (RETAINING, ZERO_RETENTION):
        return False
    set_at = value.get("set_at")
    return isinstance(set_at, (int, float)) and math.isfinite(set_at)


class SessionLedger:
    """The recorded retention boundary of each session, by session id."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else ledger_path()

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError) as error:
            raise LedgerError("read") from error
        # One damaged entry could be the zero-retention session that asks now.
        if not isinstance(raw, Mapping) or not all(map(_is_entry, raw.values())):
            raise LedgerError("read")
        oldest = time.time() - RETAINING_TTL_SECONDS
        return {
            key: dict(value)
            for key, value in raw.items()
            if value["boundary"] == ZERO_RETENTION or value["set_at"] >= oldest
        }

    def _write(self, sessions: Mapping[str, Mapping[str, Any]]) -> None:
        # Write beside the target and replace it, so a crash mid-write leaves the
        # previous ledger rather than a truncated one.
        scratch = self.path.with_suffix(".json.new")
        try:
            scratch.write_text(json.dumps(sessions, sort_keys=True), encoding="utf-8")
            scratch.replace(self.path)
        except OSError as error:
            raise LedgerError("write") from error

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One process at a time, so that two sessions cannot lose each other's entry."""

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.with_suffix(".lock").open("w", encoding="utf-8")
        except OSError as error:
            raise LedgerError("write") from error
        with handle:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def boundary(self, session_id: str, sources: Sequence[Any] = ()) -> str | None:
        """The boundary of a session, or what it takes from its sources."""

        return _side(self._read(), session_id, sources)

    def establish(
        self,
        session_id: str,
        boundary: str,
        *,
        sources: Sequence[Any] = (),
        restart: bool = False,
    ) -> str | None:
        """The session's boundary. The first caller sets it; a restart sets it again.

        A caller that asks for the retaining side does not get it when a source of the
        session is on the other side or unknown. Then nothing is recorded.
        """

        with self._locked():
            sessions = self._read()
            if restart:
                sessions.pop(session_id, None)
            side = _side(sessions, session_id, sources)
            if session_id in sessions or (side is not None and boundary == RETAINING):
                return side
            sessions[session_id] = {"boundary": boundary, "set_at": time.time()}
            self._write(sessions)
            return boundary


def _ledger_help(path: Path, verb: str) -> str:
    """What is wrong with the ledger, and how to repair it."""

    return (
        f"agent-guard cannot {verb} its session record {path}, so it cannot check that this "
        "session stays with one kind of provider. Repair the file, its permissions or the disk "
        "space. If the file is damaged, move it away and agent-guard starts a new one. Every "
        "open session then chooses its side again, so close your zero-retention sessions first."
    )


def one_retention_boundary_per_session(
    request: Request, ledger: SessionLedger | None = None
) -> Result | None:
    """Refuse a model request that crosses the session's retention boundary."""

    if request.event != MODEL_REQUEST_EVENT:
        return None

    session_id = request.input.get("session_id") or request.input.get("sessionID")
    provider, model = _provider_and_model(request.input)
    if not isinstance(session_id, str) or not session_id or not provider:
        return Result(
            Decision.DENY,
            "This model request does not name its session and its provider, so agent-guard "
            "cannot check where the conversation goes. Correct the adapter.",
            (RULE,),
        )

    # Only an explicit zero says that the session is empty. A missing or malformed
    # count must not reset the boundary, because the session may hold messages.
    count = request.input.get("message_count")
    is_empty = isinstance(count, int) and not isinstance(count, bool) and count == 0

    # A request of the harness itself, such as "title" or "compaction".
    kind = request.input.get("kind")
    is_helper = isinstance(kind, str) and kind not in ("", "primary")

    # Where a fork or a subagent comes from, the nearest first. Anything that is not an id
    # stands for a source that the adapter could not look up.
    sources = request.input.get("source_session_ids", [])
    if not isinstance(sources, list):
        sources = [None]

    store = ledger if ledger is not None else SessionLedger()
    wanted = boundary_for(provider, model)
    # The model is part of the name, because two models of one provider can differ.
    name = f"{provider}/{model}" if model else provider
    if wanted is None:
        only_this = f" To decide for this model only, add {name}." if model else ""
        return Result(
            Decision.DENY,
            f"agent-guard does not know whether {name} keeps data. Find out, add {provider} to "
            f"{ZERO_RETENTION_VARIABLE} or to {RETAINING_VARIABLE}, and restart the harness."
            f"{only_this}",
            (RULE,),
        )
    # A compaction can be the only request that a session ever sends. When its model keeps
    # data, it can be a model that nobody chose for the conversation, so it sets nothing.
    sets_side = not is_helper or (kind == "compaction" and wanted == ZERO_RETENTION)
    try:
        if sets_side:
            restart = is_empty and not is_helper
            established = store.establish(session_id, wanted, sources=sources, restart=restart)
        else:
            established = store.boundary(session_id, sources)
    except LedgerError as error:
        return Result(Decision.DENY, _ledger_help(store.path, str(error)), (RULE,))

    if wanted == established or (established in (None, UNKNOWN) and wanted == ZERO_RETENTION):
        return None

    if established == UNKNOWN:
        return Result(
            Decision.DENY,
            "agent-guard cannot find out which session this one comes from. If that is a "
            f"zero-retention session, {name} would get its messages and retain them. Use a "
            f"zero-retention model here, or start a new session to use {name}.",
            (RULE,),
        )

    if established is None:
        advice = ""
        if kind == "compaction":
            advice = (
                " The messages are too long for the model of this session. Start a new session "
                "with a shorter message, or choose a model with a larger context."
            )
        return Result(
            Decision.DENY,
            f"The harness asked {name} for a {kind} before the conversation chose its model. "
            f"{name} retains data, so the first message does not go there.{advice}",
            (RULE,),
        )

    holds, advice = "This session holds messages written with", ""
    if wanted == RETAINING:
        start = f"{holds} a zero-retention model."
        if sources:
            start = f"{holds} a zero-retention model, or it comes from a session that does."
            advice = " A subagent needs a zero-retention model here."
        detail = (
            f"{start} Sending them to {name} would disclose them to a provider that retains data."
        )
    else:
        detail = (
            f"{holds} a provider that retains data. "
            f"Continuing on {name} would put retained content into a zero-retention session."
        )

    return Result(Decision.DENY, f"{detail} Start a new session to use {name}.{advice}", (RULE,))

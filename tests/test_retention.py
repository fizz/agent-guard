"""The retention boundary rule, including what it must never store."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_guard.policy import evaluate
from agent_guard.protocol import MODEL_REQUEST_EVENT, Decision, Request
from agent_guard.retention import (
    RETAINING,
    ZERO_RETENTION,
    SessionLedger,
    boundary_for,
    provider_of,
)

PRIVATE = {"providerID": "private-cloud", "modelID": "model-a"}
HOSTED = {"providerID": "openai", "modelID": "model-b"}


@pytest.fixture(autouse=True)
def providers(monkeypatch):
    """The operator has said that "private-cloud" keeps no data."""

    monkeypatch.setenv("AGENT_GUARD_ZERO_RETENTION_PROVIDERS", "private-cloud")
    monkeypatch.delenv("AGENT_GUARD_RETAINING_PROVIDERS", raising=False)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD_STATE_DIR", str(tmp_path))
    return SessionLedger(tmp_path / "sessions.json")


def model_request(session_id: str, model, message_count: int) -> Request:
    return Request(
        version=1,
        harness="test",
        event=MODEL_REQUEST_EVENT,
        tool="model",
        input={"session_id": session_id, "model": model, "message_count": message_count},
    )


def test_a_session_may_start_on_either_side(ledger):
    assert evaluate(model_request("s1", PRIVATE, 0)).decision is Decision.ALLOW
    assert evaluate(model_request("s2", HOSTED, 0)).decision is Decision.ALLOW


def test_staying_on_one_side_is_allowed(ledger):
    evaluate(model_request("s1", PRIVATE, 0))
    assert evaluate(model_request("s1", PRIVATE, 4)).decision is Decision.ALLOW


def test_zero_retention_session_refuses_a_retaining_provider(ledger):
    evaluate(model_request("s1", PRIVATE, 0))
    result = evaluate(model_request("s1", HOSTED, 4))
    assert result.decision is Decision.DENY
    assert "one-retention-boundary-per-session" in result.rules
    assert "disclose" in result.reason


def test_retaining_session_refuses_a_zero_retention_provider(ledger):
    evaluate(model_request("s2", HOSTED, 0))
    result = evaluate(model_request("s2", PRIVATE, 4))
    assert result.decision is Decision.DENY


def test_each_session_keeps_its_own_boundary(ledger):
    evaluate(model_request("s1", PRIVATE, 0))
    evaluate(model_request("s2", HOSTED, 0))
    assert evaluate(model_request("s2", HOSTED, 9)).decision is Decision.ALLOW
    assert evaluate(model_request("s1", HOSTED, 9)).decision is Decision.DENY


def test_the_boundary_survives_a_new_process(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_GUARD_STATE_DIR", str(tmp_path))
    evaluate(model_request("s1", PRIVATE, 0))
    # A fresh ledger object stands in for the next subprocess run.
    assert SessionLedger(tmp_path / "sessions.json").boundary("s1") == ZERO_RETENTION
    assert evaluate(model_request("s1", HOSTED, 2)).decision is Decision.DENY


def test_a_provider_that_nobody_listed_is_refused(ledger, tmp_path):
    result = evaluate(model_request("s1", "some-local-runtime/model", 0))
    assert result.decision is Decision.DENY
    assert result.rules == ("one-retention-boundary-per-session",)
    assert "some-local-runtime" in result.reason
    assert "AGENT_GUARD_ZERO_RETENTION_PROVIDERS" in result.reason
    assert "AGENT_GUARD_RETAINING_PROVIDERS" in result.reason
    # The refused request sets no boundary.
    assert not (tmp_path / "sessions.json").exists()


def test_an_operator_names_the_providers(monkeypatch):
    monkeypatch.setenv("AGENT_GUARD_RETAINING_PROVIDERS", "acme-hosted , Other")
    monkeypatch.setenv("AGENT_GUARD_ZERO_RETENTION_PROVIDERS", "local, anthropic, other")
    assert boundary_for("acme-hosted") == RETAINING
    assert boundary_for("local") == ZERO_RETENTION
    assert boundary_for("openai") == RETAINING
    assert boundary_for("still-unlisted") is None
    # An agreement with a listed provider replaces the default.
    assert boundary_for("anthropic") == ZERO_RETENTION
    # A provider in both of the operator's lists keeps data.
    assert boundary_for("other") == RETAINING


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"providerID": "private-cloud"}, "private-cloud"),
        ({"provider": "openai"}, "openai"),
        ("openai/model-b", "openai"),
        ("private-cloud", "private-cloud"),
        ("OpenAI/x", "openai"),
        ({}, ""),
        (None, ""),
    ],
)
def test_provider_is_read_from_every_reported_shape(value, expected):
    assert provider_of(value) == expected


def test_other_events_are_not_this_rule_s_business(ledger):
    request = Request(
        version=1,
        harness="test",
        event="pre_tool",
        tool="shell",
        input={"command": "ls"},
    )
    assert evaluate(request).decision is Decision.ALLOW


@pytest.mark.parametrize(
    "fields",
    [{"model": HOSTED}, {"session_id": "s1"}, {"session_id": "s1", "model": {"id": "m"}}, {}],
)
def test_a_request_without_a_session_or_a_provider_is_refused(ledger, fields):
    request = Request(1, "test", MODEL_REQUEST_EVENT, "model", input=fields)
    result = evaluate(request)
    assert result.decision is Decision.DENY
    assert "session" in result.reason


def test_the_ledger_never_stores_conversation_content(tmp_path, monkeypatch):
    """The content this rule protects must not pass through the guard."""

    monkeypatch.setenv("AGENT_GUARD_STATE_DIR", str(tmp_path))
    secret = "patient name and diagnosis"
    request = Request(
        version=1,
        harness="test",
        event=MODEL_REQUEST_EVENT,
        tool="model",
        input={
            "session_id": "s1",
            "model": PRIVATE,
            "message_count": 3,
            # An adapter should never send this. If one does, it must not land.
            "messages": [{"role": "user", "text": secret}],
        },
    )
    evaluate(request)
    written = (tmp_path / "sessions.json").read_text(encoding="utf-8")
    assert secret not in written
    assert json.loads(written)["s1"].keys() == {"boundary", "set_at"}


@pytest.mark.parametrize(
    "damage",
    [
        "{not json",
        "[]",
        "",
        "[" * 200_000,
        # One damaged entry, for this session or for another one.
        '{"s1": "zero-retention"}',
        '{"s1": {"boundary": "zero", "set_at": 1}}',
        '{"s1": {"boundary": "zero-retention", "set_at": "today"}}',
        '{"s2": {"boundary": "zero-retention"}}',
        '{"s1": {"boundary": "zero-retention", "set_at": NaN}}',
    ],
)
@pytest.mark.parametrize("count", [0, 7])
def test_a_ledger_that_cannot_be_read_refuses_the_request(tmp_path, monkeypatch, damage, count):
    monkeypatch.setenv("AGENT_GUARD_STATE_DIR", str(tmp_path))
    path = tmp_path / "sessions.json"
    path.write_text(damage, encoding="utf-8")
    result = evaluate(model_request("s1", HOSTED, count))
    assert result.decision is Decision.DENY
    assert result.rules == ("one-retention-boundary-per-session",)
    # The message names the file and what to do with it. The policy leaves the file alone.
    assert str(path) in result.reason
    assert "Repair" in result.reason
    assert path.read_text(encoding="utf-8") == damage
    path.rename(tmp_path / "damaged.json")
    assert evaluate(model_request("s1", HOSTED, count)).decision is Decision.ALLOW


def test_a_ledger_that_cannot_be_written_refuses_the_request(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("", encoding="utf-8")
    monkeypatch.setenv("AGENT_GUARD_STATE_DIR", str(tmp_path / "file" / "state"))
    result = evaluate(model_request("s1", PRIVATE, 7))
    assert result.decision is Decision.DENY
    assert str(tmp_path / "file" / "state") in result.reason


@pytest.mark.parametrize("count", [None, "0", -1, False])
def test_only_an_explicit_zero_resets_the_boundary(ledger, count):
    evaluate(model_request("s1", PRIVATE, 1))
    assert evaluate(model_request("s1", HOSTED, count)).decision is Decision.DENY
    assert evaluate(model_request("s1", HOSTED, 0)).decision is Decision.ALLOW
    assert evaluate(model_request("s1", PRIVATE, 1)).decision is Decision.DENY


def test_sessions_that_start_together_all_keep_their_boundary(tmp_path):
    path = tmp_path / "sessions.json"
    names = [f"s{number}" for number in range(40)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda name: SessionLedger(path).establish(name, ZERO_RETENTION), names))
    assert {SessionLedger(path).boundary(name) for name in names} == {ZERO_RETENTION}


def test_only_a_retaining_session_expires(tmp_path, monkeypatch):
    """A forgotten zero-retention session could later send its messages to anybody."""

    monkeypatch.setenv("AGENT_GUARD_STATE_DIR", str(tmp_path))
    old = {
        "s1": {"boundary": ZERO_RETENTION, "set_at": 0},
        "s2": {"boundary": RETAINING, "set_at": 0},
    }
    (tmp_path / "sessions.json").write_text(json.dumps(old), encoding="utf-8")
    assert evaluate(model_request("s1", HOSTED, 7)).decision is Decision.DENY
    assert evaluate(model_request("s2", PRIVATE, 7)).decision is Decision.ALLOW

from __future__ import annotations

import unittest

from agent_guard import Decision, Request, evaluate


def request(*, tool: str = "shell", **input_values: str) -> Request:
    return Request(
        version=1,
        harness="test",
        event="pre_tool",
        tool=tool,
        input=input_values,
    )


class PolicyTests(unittest.TestCase):
    def test_allows_ordinary_command(self) -> None:
        result = evaluate(request(command="git status --short"))
        self.assertEqual(result.decision, Decision.ALLOW)

    def test_blocks_self_approval_command(self) -> None:
        result = evaluate(request(command="pr-voice-approve b4143bb"))
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-self-approval",))

    def test_blocks_local_approval_route(self) -> None:
        result = evaluate(request(command="curl http://localhost:8919/approve/pr-voice/b4143bb"))
        self.assertEqual(result.decision, Decision.DENY)

    def test_blocks_tmp_write(self) -> None:
        result = evaluate(request(tool="write", path="/private/tmp/report.md", content="hello"))
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_blocks_macos_process_tmp_write(self) -> None:
        result = evaluate(
            request(
                tool="write",
                path="/private/var/folders/3y/example/T/agent-output.md",
                content="hello",
            )
        )
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_allows_macos_cache_path(self) -> None:
        result = evaluate(
            request(
                tool="write",
                path="/private/var/folders/3y/example/C/cache-index.json",
                content="hello",
            )
        )
        self.assertEqual(result.decision, Decision.ALLOW)

    def test_blocks_tmp_path_in_opencode_apply_patch(self) -> None:
        result = evaluate(
            request(
                tool="apply_patch",
                patch_text="*** Begin Patch\n*** Add File: /private/tmp/agent-output.md\n+hello\n*** End Patch",
            )
        )
        self.assertEqual(result.decision, Decision.DENY)

    def test_blocks_aws_credential_in_claude_memory(self) -> None:
        result = evaluate(
            request(
                tool="write",
                path="/Users/fizz/.claude/memory/credentials.md",
                content="AWS_ACCESS_KEY_ID=AKIAABCDEFGHIJKLMNOP",
            )
        )
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-secret-to-durable-memory",))

    def test_allows_a_normal_project_env_example(self) -> None:
        result = evaluate(
            request(tool="write", path="/Users/fizz/Sites/example/.env.example", content="API_KEY=replace-me")
        )
        self.assertEqual(result.decision, Decision.ALLOW)


class ProtocolTests(unittest.TestCase):
    def test_requires_contract_fields(self) -> None:
        with self.assertRaisesRegex(ValueError, "tool"):
            Request.from_dict({"version": 1, "harness": "test", "event": "pre_tool"})

    def test_rejects_unknown_protocol_version(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported"):
            Request.from_dict({"version": 2, "harness": "test", "event": "pre_tool", "tool": "shell"})


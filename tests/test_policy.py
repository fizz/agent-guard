from __future__ import annotations

import os
import unittest
from unittest import mock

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

    def test_requires_human_review_for_gh_pr_create(self) -> None:
        result = evaluate(
            request(
                command='gh pr create --title "Reviewed title" --body "Reviewed body"',
            )
        )
        self.assertEqual(result.decision, Decision.ASK)
        self.assertEqual(result.rules, ("human-pr-voice-approval",))
        self.assertIn("Reviewed title", result.reason)
        self.assertIn("Reviewed body", result.reason)
        self.assertIn("fingerprint", result.reason)

    def test_personal_repo_does_not_require_team_pr_review(self) -> None:
        with mock.patch.dict(os.environ, {"AGENT_GUARD_PERSONAL_GITHUB_OWNER": "octocat"}):
            result = evaluate(
                request(
                    command='gh pr create --repo octocat/project --title "Mine" --body "My call"',
                )
            )
        self.assertEqual(result.decision, Decision.ALLOW)

    def test_fails_closed_for_unreadable_pr_body(self) -> None:
        result = evaluate(request(command="gh pr create --fill"))
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("human-pr-voice-approval",))

    def test_requires_human_review_for_direct_forge_api_write(self) -> None:
        result = evaluate(
            request(
                command=(
                    "curl -X POST https://api.github.com/repos/acme/project/pulls "
                    '-d \'{"title":"API title","body":"API body"}\''
                ),
            )
        )
        self.assertEqual(result.decision, Decision.ASK)
        self.assertIn("API body", result.reason)

    def test_blocks_agent_guard_approval_command(self) -> None:
        result = evaluate(request(command="agent-guard approve-pr abc1234"))
        self.assertEqual(result.decision, Decision.DENY)

    def test_blocks_tmp_write(self) -> None:
        result = evaluate(request(tool="write", path="/private/tmp/report.md", content="hello"))
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_blocks_pandoc_output_to_private_tmp(self) -> None:
        result = evaluate(
            request(command="pandoc resume.md --pdf-engine=xelatex -o /private/tmp/resume.pdf")
        )
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_blocks_pandoc_output_flag_forms_and_tmpdir_variable(self) -> None:
        for command in (
            "pandoc resume.md --output=/tmp/resume.pdf",
            'pandoc resume.md --output "$TMPDIR/resume.pdf"',
            "pandoc resume.md -o/private/tmp/resume.pdf",
        ):
            with self.subTest(command=command):
                result = evaluate(request(command=command))
                self.assertEqual(result.decision, Decision.DENY)
                self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_blocks_shell_redirection_and_tee_to_tmp(self) -> None:
        for command in (
            "printf report > /private/tmp/report.txt",
            "printf report 2>> /tmp/report.log",
            "generate-report | tee /private/tmp/report.txt",
        ):
            with self.subTest(command=command):
                result = evaluate(request(command=command))
                self.assertEqual(result.decision, Decision.DENY)
                self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_blocks_download_outputs_to_tmp(self) -> None:
        for command in (
            "curl https://example.test/file -o /private/tmp/file",
            "wget https://example.test/file -O /tmp/file",
            "wget https://example.test/file --directory-prefix=/private/tmp",
        ):
            with self.subTest(command=command):
                result = evaluate(request(command=command))
                self.assertEqual(result.decision, Decision.DENY)
                self.assertEqual(result.rules, ("no-ephemeral-artifacts",))

    def test_allows_tmp_mentions_reads_and_approved_topic_tmp_output(self) -> None:
        for command in (
            "grep /tmp config.txt",
            "cat /private/tmp/report.txt",
            "grep /tmp config.txt > ~/tmp/resume/output.txt",
            "pandoc resume.md -o ~/tmp/resume/resume.pdf",
        ):
            with self.subTest(command=command):
                self.assertEqual(evaluate(request(command=command)).decision, Decision.ALLOW)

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
                patch_text=(
                    "*** Begin Patch\n*** Add File: /private/tmp/agent-output.md\n"
                    "+hello\n*** End Patch"
                ),
            )
        )
        self.assertEqual(result.decision, Decision.DENY)

    def test_blocks_aws_credential_in_claude_memory(self) -> None:
        result = evaluate(
            request(
                tool="write",
                path="/home/me/.claude/memory/credentials.md",
                content="AWS_ACCESS_KEY_ID=AKIAABCDEFGHIJKLMNOP",
            )
        )
        self.assertEqual(result.decision, Decision.DENY)
        self.assertEqual(result.rules, ("no-secret-to-durable-memory",))

    def test_allows_a_normal_project_env_example(self) -> None:
        result = evaluate(
            request(
                tool="write",
                path="/home/me/Sites/example/.env.example",
                content="API_KEY=replace-me",
            )
        )
        self.assertEqual(result.decision, Decision.ALLOW)


class ProtocolTests(unittest.TestCase):
    def test_requires_contract_fields(self) -> None:
        with self.assertRaisesRegex(ValueError, "tool"):
            Request.from_dict({"version": 1, "harness": "test", "event": "pre_tool"})

    def test_rejects_unknown_protocol_version(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported"):
            Request.from_dict(
                {"version": 2, "harness": "test", "event": "pre_tool", "tool": "shell"}
            )

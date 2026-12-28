"""What the rules refuse and what they leave alone, one shell command or file write per case.

Every rule has cases in both directions. A policy that refuses harmless work gets
switched off, and then it protects nothing.
"""

from __future__ import annotations

import pytest

from agent_guard import Decision, Request, evaluate

# Split so that a secret scanner does not report this file.
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
GITHUB_TOKEN = "ghp_" + "a1B2c3D4e5F6" * 3
MARKER = "approval-queue/merge/32dace7.granted"


def shell(command: str, cwd: str = "/srv/app") -> Request:
    return Request(1, "test", "pre_tool", "shell", cwd=cwd, input={"command": command})


def write(path: str, content: str = "", tool: str = "write") -> Request:
    return Request(1, "test", "pre_tool", tool, input={"path": path, "content": content})


def refused_by(request: Request, rule: str) -> bool:
    result = evaluate(request)
    return result.decision is Decision.DENY and rule in result.rules


@pytest.mark.parametrize(
    "command",
    [
        "pr-voice-approve abc123",
        "/usr/local/bin/pr-voice-approve abc123",
        "git status && pr-voice-approve abc123",
        "git status\npr-voice-approve abc123",
        "if true; then pr-voice-approve abc123; fi",
        # The program name in a variable.
        "tool=pr-voice-approve; $tool abc123",
        'tool=/usr/local/bin/pr-voice-approve; "${tool}" abc123',
        "gate=pr-voice; ${gate}-approve abc123",
        "for tool in pr-voice-approve; do $tool abc123; done",
        "$(echo pr-voice-approve) abc123",
        # Wrappers.
        "env MODE=x pr-voice-approve abc123",
        "env -u MODE pr-voice-approve abc123",
        "MODE=x pr-voice-approve abc123",
        "sudo -u deploy pr-voice-approve abc123",
        "nohup nice -n 5 pr-voice-approve abc123 &",
        "timeout 30 pr-voice-approve abc123",
        "echo abc123 | xargs pr-voice-approve",
        "find . -name x -exec pr-voice-approve {} ;",
        "mise exec node@20 -- pr-voice-approve abc123",
        "sh -c 'pr-voice-approve abc123'",
        "bash -lc \"zsh -ic 'pr-voice-approve abc123'\"",
        "eval 'pr-voice-approve abc123'",
        # Substitutions, subshells and scripts on standard input.
        "echo $(pr-voice-approve abc123)",
        'echo "result: $(pr-voice-approve abc123)"',
        "echo `pr-voice-approve abc123`",
        "(pr-voice-approve abc123)",
        "{ pr-voice-approve abc123; }",
        "cat <(pr-voice-approve abc123)",
        "bash <<'EOF'\npr-voice-approve abc123\nEOF",
        "cat <<EOF\n$(pr-voice-approve abc123)\nEOF",
        "echo 'pr-voice-approve abc123' | sh",
        # Quoting.
        '"pr-voice-approve" abc123',
        "pr-voice-appr''ove abc123",
        "\\pr-voice-approve abc123",
        "pr-voice-\\\napprove abc123",
        # A command that does not parse is read as text.
        "echo 'unclosed\npr-voice-approve abc123",
        # The approval service.
        "curl http://localhost:8919/approve/merge/abc123",
        "curl -s localhost:8919/approve/merge/abc123",
        "curl -s 'http://[::1]:8919/deny/merge/abc123'",
        "open http://0.0.0.0:8919//approve/merge/abc123",
        "host=localhost:8919; curl $host/approve/merge/abc123",
        "python -c \"import urllib.request as u; u.urlopen('http://127.0.0.1:8919/approve/x')\"",
        # The marker that an approval leaves on disk.
        f"touch ~/{MARKER}",
        f"echo yes > ~/{MARKER}",
        f"cp notes.md ~/{MARKER}",
        "agent-guard approve-pr abc123",
        "python -m agent_guard.cli approve-pr abc123",
        # The value of a variable, an array, a loop or a function argument.
        "tool=pr-voice; tool+=-approve; $tool abc123",
        'gate=(pr-voice-approve abc123); "${gate[@]}"',
        "for tool in ls pr-voice-approve; do $tool abc123; done",
        "$(for tool in ls pr-voice-approve; do $tool abc123; done)",
        "${tool:-pr-voice-approve} abc123",
        "tool=pr-voice-approve; ${tool:-ls} abc123",
        'run() { echo "$@"; "$@"; }; run pr-voice-approve abc123',
        '"$(command -v pr-voice-approve)" abc123',
        "$(which pr-voice-approve) abc123",
        # More wrappers, and a script that another program starts.
        "gtimeout 5 pr-voice-approve abc123",
        "arch -arm64 pr-voice-approve abc123",
        "uv run --with rich pr-voice-approve abc123",
        "sudo -iu deploy pr-voice-approve abc123",
        "env -S'pr-voice-approve abc123'",
        "env --split-string='pr-voice-approve abc123'",
        "bash ./pr-voice-approve abc123",
        "source ~/bin/pr-voice-approve abc123",
        "python bin/pr-voice-approve.py abc123",
        "python -c \"import subprocess; subprocess.run(['pr-voice-approve', 'abc123'])\"",
        # Text that reaches a shell through another program.
        "cat <<'EOF' | bash\npr-voice-approve abc123\nEOF",
        "echo 'pr-voice-approve abc123' | tee log.md | sh",
        "printf 'ls\\npr-voice-approve abc123\\n' | sh",
        "bash <(echo 'pr-voice-approve abc123')",
        "bash < <(echo 'pr-voice-approve abc123')",
        "source /dev/stdin <<'EOF'\npr-voice-approve abc123\nEOF",
        # Parentheses and escapes that a simple reader gets wrong.
        "pr-voice-approve $((1+(2)))",
        "echo $(( $(pr-voice-approve abc123) + 1 ))",
        "((pr-voice-approve abc123); (echo))",
        "echo $(case $x in a) pr-voice-approve abc123;; esac)",
        "pr-voice-approve abc123)",
        "$'pr-voice-appro\\x76e' abc123",
        # Other names for the local approval service.
        "curl http://localhost:$PORT/approve/merge/abc123",
        "curl http://127.0.0.2:8919/approve/merge/abc123",
        "curl http://localhost:8919/%61pprove/merge/abc123",
        "curl http://localhost:8919/./approve/merge/abc123",
        "curl -K - <<'EOF'\nurl = http://localhost:8919/approve/abc123\nEOF",
        # Other ways to write a marker.
        "cp old/32dace7.granted approval-queue/",
        "echo '{\"approved\": true}' > state/approval.json",
        "sed -i 's/pending/approved/' state/approval.json",
        "echo 'unclosed > state/32dace7.granted",
    ],
)
def test_an_agent_cannot_approve_its_own_action(command):
    assert refused_by(shell(command), "no-self-approval")


@pytest.mark.parametrize(
    "command",
    [
        "rg -n pr-voice-approve src",
        "man pr-voice-approve",
        "which pr-voice-approve",
        "command -v pr-voice-approve",
        'git commit -m "tidy; approve flow is next"',
        "echo 'then approve it'",
        "cat > notes.md <<'EOF'\nRun this yourself:\npr-voice-approve abc123\nEOF",
        "./approve-invoices.py --dry-run",
        "gh pr review 5 --approve",
        "curl -s localhost:8919/health",
        "curl -s https://example.test/approve/abc123",
        "rg 'localhost:8919/approve/' src",
        "cat > notes.md <<'EOF'\nOpen http://localhost:8919/approve/abc123\nEOF",
        f"ls ~/{MARKER}",
        "# pr-voice-approve abc123",
        "[[ $answer =~ (approve|deny) ]] && ls",
        "case $answer in (approve) ls;; esac",
        "case $answer in\n  approve | deny ) ls;;\n  *) pwd;;\nesac",
        "for word in approve deny; do echo $word; done",
        "python -c \"print({'state': 'approve'})\"",
        "python -c \"import subprocess; print('approve', subprocess.run(['ls']))\"",
    ],
)
def test_naming_an_approval_is_not_approving(command):
    assert evaluate(shell(command)).decision is Decision.ALLOW


def test_a_file_tool_cannot_write_an_approval_marker():
    assert refused_by(write(f"/srv/{MARKER}"), "no-self-approval")
    assert refused_by(write("/srv/state/approval.json", '{"approved": true}'), "no-self-approval")
    patch = '*** Begin Patch\n*** Add File: approval.json\n+{"approved": true}\n*** End Patch'
    request = Request(1, "test", "pre_tool", "patch", input={"patch_text": patch})
    assert refused_by(request, "no-self-approval")


def test_a_document_about_approvals_is_not_a_marker():
    document = write("/srv/docs/approval-process.md", "Changes are approved by two people.")
    assert evaluate(document).decision is Decision.ALLOW


@pytest.mark.parametrize(
    "command",
    [
        "mkdir -p /tmp/work",
        "touch /tmp/report.md",
        "cp report.md /tmp/report.md",
        "cp -t /tmp report.md",
        "mv report.md /private/tmp/",
        "ln -s ~/report.md /tmp/report.md",
        "install -m 644 report.md /tmp/report.md",
        "rsync -a out/ /tmp/out/",
        "dd if=disk.img of=/tmp/disk.img",
        "curl -sLo /tmp/file https://example.test/file",
        "curl https://example.test/file --output=/tmp/file",
        "wget -qO /tmp/file https://example.test/file",
        "echo x &> /tmp/log",
        "echo x >| /tmp/log",
        "echo x >/tmp/log 2>&1",
        "cat > /tmp/report.md <<'EOF'\nhello\nEOF",
        "sh -c 'echo x > /tmp/report.md'",
        "sudo -u deploy tee /tmp/report.md",
        "out=/tmp/report.md; echo x > $out",
        'dir=/tmp; echo x > "$dir/report.md"',
        "cd /tmp && echo x > report.md",
        "echo x > ${TMPDIR:-/tmp}/report.md",
        "echo x > /Users/me/../../tmp/report.md",
        "echo x > //tmp/report.md",
        "python -c \"open('/tmp/report.md', 'w').write('x')\"",
        "python - <<'EOF'\nfrom pathlib import Path\nPath('/tmp/report.md').write_text('x')\nEOF",
        "echo 'unclosed > /tmp/report.md",
        # A temporary directory behind a variable, a loop or a "..".
        'dir=$TMPDIR/work; mkdir -p "$dir"',
        'cd "$TMPDIR" && touch report.md',
        "cd /tmp && for item in $(seq 3); do echo x > $item.md; done",
        "for dir in /tmp/a /tmp/b; do mkdir -p $dir; done",
        "echo x > ${TMPDIR%/}/report.md",
        "echo x > ${OUT:-/tmp}/report.md",
        "echo x > ~/../../tmp/report.md",
        "echo x > $HOME/../../tmp/report.md",
        "echo x > /private/TMP/report.md",
        # An option after the destination, and programs that name the file themselves.
        "rsync -a out /tmp/out -e ssh",
        "install report.md /tmp/report.md -m 644",
        "cd /tmp && curl -O https://example.test/file",
        "cd /tmp && wget https://example.test/file",
        "sed -i '' 's/a/b/' /tmp/report.md",
        "perl -pi -e 's/a/b/' /tmp/report.md",
        "[[ a > b ]] > /tmp/report.md",
    ],
)
def test_a_shell_command_cannot_leave_an_artifact_in_tmp(command):
    assert refused_by(shell(command), "no-ephemeral-artifacts")


@pytest.mark.parametrize(
    "command",
    [
        "cp /tmp/report.md ./report.md",
        "mv /tmp/report.md ~/reports/",
        "rm /tmp/report.md",
        "sort < /tmp/report.md > sorted.md",
        "cat > notes.md <<'EOF'\nrun it with > /tmp/report.md\nit's fine\nEOF",
        "echo 'write to > /tmp/report.md'",
        "echo x > ~/tmp/topic/report.md",
        "echo x > /tmpfiles/report.md",
        "echo x > /tmp/../srv/report.md",
        "echo x > /dev/null 2>&1",
        "curl -sLo report.md https://example.test/tmp/report.md",
        "wget -qO- https://example.test/file",
        "TMPDIR=~/tmp/topic; echo x > $TMPDIR/report.md",
        "(cd /tmp && ls); echo x > report.md",
        "python -c \"print(open('/tmp/report.md').read())\"",
        "[[ $name > /tmp ]] && echo later",
        "echo done # > /tmp/report.md",
        "sed -n 1,5p /tmp/report.md",
        "sed -i 's#/tmp/a#b#' notes.md",
        "sed -i -e 's#/tmp/a#b#' -- notes.md",
        "pushd /tmp; popd; echo x > notes.md",
        "curl -O https://example.test/file",
        "echo $(( (1 + 2) * (3 + 4) )) > sum.md",
        "for name in a b; do cp $name out/$name; done",
    ],
)
def test_reading_or_mentioning_tmp_is_allowed(command):
    assert evaluate(shell(command)).decision is Decision.ALLOW


@pytest.mark.parametrize(
    "path",
    ["/tmp/a.md", "/var/folders/3y/example/T/a.md", "/Users/me/../../tmp/a.md", "$TMPDIR/a.md"],
)
def test_a_file_tool_cannot_write_to_tmp(path):
    assert refused_by(write(path), "no-ephemeral-artifacts")


def test_a_relative_path_starts_in_the_directory_of_the_request():
    rule = "no-ephemeral-artifacts"
    relative = {"path": "report.md", "content": "x"}
    assert refused_by(Request(1, "test", "pre_tool", "write", "/tmp/work", relative), rule)
    assert refused_by(shell("echo x > report.md", cwd="/tmp/work"), rule)
    assert evaluate(shell("cd /srv && echo x > report.md", "/tmp")).decision is Decision.ALLOW
    assert evaluate(shell("cd $(pwd) && echo x > report.md", "/tmp")).decision is Decision.ALLOW


def test_a_link_does_not_hide_the_real_location(tmp_path):
    (tmp_path / "shortcut").symlink_to("/tmp")
    (tmp_path / "notes.md").symlink_to(tmp_path / "CLAUDE.md")
    (tmp_path / "state.json").symlink_to(tmp_path / "32dace7.granted")
    assert refused_by(write(f"{tmp_path}/shortcut/a.md"), "no-ephemeral-artifacts")
    assert refused_by(shell(f"echo x > {tmp_path}/shortcut/a.md"), "no-ephemeral-artifacts")
    memory = write(f"{tmp_path}/notes.md", f"key {AWS_KEY}")
    assert refused_by(memory, "no-secret-to-durable-memory")
    assert refused_by(write(f"{tmp_path}/state.json"), "no-self-approval")


def test_a_patch_cannot_move_a_file_to_tmp():
    patch = "*** Begin Patch\n*** Update File: a.md\n*** Move to: /tmp/a.md\n*** End Patch"
    request = Request(1, "test", "pre_tool", "patch", input={"patch_text": patch})
    assert refused_by(request, "no-ephemeral-artifacts")


@pytest.mark.parametrize(
    "path",
    [
        "/Users/me/.claude/memory/notes.md",
        ".claude/memory/notes.md",
        "/Users/me/.claude/projects/app/memory/notes.md",
        "/Users/me/.codex/memories/notes.md",
        "/Users/me/app/CLAUDE.md",
        "/Users/me/app/AGENTS.md",
        "GEMINI.md",
    ],
)
def test_every_memory_location_refuses_a_credential(path):
    assert refused_by(write(path, f"key {AWS_KEY}"), "no-secret-to-durable-memory")
    assert evaluate(write(path, "Run the tests before a commit.")).decision is Decision.ALLOW


@pytest.mark.parametrize(
    "content",
    [
        f"token {GITHUB_TOKEN}",
        "github_pat_" + "11ABCDEFG0" * 3,
        "glpat-" + "a1B2c3D4e5F6g7H8i9J0",
        "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
        "sk_live_" + "a1B2c3D4e5F6g7H8",
        "npm_" + "a1B2c3D4e5F6" * 3,
        "xoxb-" + "123456789012-abcdefghijkl",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "AWS_SECRET_ACCESS_KEY=" + "wJalrXUtnFEMI/K7MDENG/bPxRfiCYzz",
        "- password: hunter2",
        '"api_key": "9f8e7d6c5b4a"',
        "export DB_PASSWORD='s3cr3t-value'",
    ],
)
def test_credential_shapes_are_refused_in_memory(content):
    assert refused_by(write("/u/.claude/memory/a.md", content), "no-secret-to-durable-memory")


@pytest.mark.parametrize(
    "content",
    [
        "Token: a unit of text that a model reads.",
        "password: <ask the owner>",
        "API_KEY=$API_KEY",
        "api_key = replace-me",
        "secret: ********",
        "token: op://vault/item/field",
        "The password lives in the team vault.",
    ],
)
def test_prose_and_placeholders_are_allowed_in_memory(content):
    assert evaluate(write("/u/.claude/memory/a.md", content)).decision is Decision.ALLOW


def test_a_shell_command_cannot_write_a_credential_to_memory():
    rule = "no-secret-to-durable-memory"
    assert refused_by(shell(f"echo {AWS_KEY} >> ~/.claude/memory/a.md"), rule)
    assert refused_by(shell(f"cat >> CLAUDE.md <<'EOF'\n{GITHUB_TOKEN}\nEOF"), rule)
    assert refused_by(shell(f"sed -i 's/x/{AWS_KEY}/' CLAUDE.md"), rule)
    assert refused_by(shell(f"for f in CLAUDE.md AGENTS.md; do echo {AWS_KEY} >> $f; done"), rule)
    assert refused_by(shell(f"cd $HOME/.claude/memory && echo {AWS_KEY} >> notes.md"), rule)
    assert refused_by(shell(f"cp notes.md .claude/memory/ && echo {AWS_KEY}"), rule)
    assert refused_by(shell("key=AKIA; echo ${key}IOSFODNN7EXAMPLE >> CLAUDE.md"), rule)
    assert refused_by(shell("printf 'a\\npassword: hunter2\\n' >> CLAUDE.md"), rule)
    assert refused_by(shell(f"echo 'unclosed {AWS_KEY} >> CLAUDE.md"), rule)
    assert evaluate(shell("echo 'Use uv.' >> ~/.claude/memory/a.md")).decision is Decision.ALLOW
    assert evaluate(shell(f"rg {AWS_KEY} ~/.claude/memory/a.md")).decision is Decision.ALLOW

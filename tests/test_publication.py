"""Pull-request prose: a human sees the exact text, or the command does not run."""

from __future__ import annotations

import subprocess

import pytest

from agent_guard import Decision, Request, evaluate

CREATE = "gh pr create --repo acme/app"
PULLS = "https://api.github.com/repos/acme/app/pulls"


@pytest.fixture(autouse=True)
def no_personal_owner(monkeypatch):
    monkeypatch.delenv("AGENT_GUARD_PERSONAL_GITHUB_OWNER", raising=False)
    monkeypatch.delenv("GH_REPO", raising=False)


def decide(command: str, cwd: str = ""):
    return evaluate(Request(1, "test", "pre_tool", "shell", cwd=cwd, input={"command": command}))


@pytest.mark.parametrize(
    "command",
    [
        f'{CREATE} --title "The title" --body "The body"',
        f"{CREATE} -t 'The title' -b 'The body'",
        f"{CREATE} --title='The title' --body='The body'",
        f"{CREATE} -t'The title' -b'The body'",
        f"{CREATE} --fill --title 'The title' --body 'The body'",
        "gh -R acme/app pr create --title 'The title' --body 'The body'",
        f"GH_TOKEN=x {CREATE} --title 'The title' --body 'The body'",
        f'sh -c \'{CREATE} --title "The title" --body "The body"\'',
        f"echo $({CREATE} --title 'The title' --body 'The body')",
        "tool=gh; $tool pr create -R acme/app --title 'The title' --body 'The body'",
        "text='The body'; " + CREATE + ' --title "The title" --body "$text"',
        CREATE + " --title 'The title' --body \"$(cat <<'EOF'\nThe body\nEOF\n)\"",
        "gh pr edit 5 -R acme/app --title 'The title' --body 'The body'",
        f'curl -X POST {PULLS} -d \'{{"title":"The title","body":"The body"}}\'',
        f'curl {PULLS} --json \'{{"title":"The title","body":"The body"}}\'',
        "curl -X PUT https://gitlab.example/api/v4/projects/acme%2Fapp/merge_requests/3 "
        '--data \'{"title":"The title","description":"The body"}\'',
        # The same request through "gh api", another host, or a longer spelling.
        "gh api repos/acme/app/pulls -f title='The title' -f body='The body' -f head=a -f base=b",
        "gh api -X PATCH /repos/acme/app/pulls/5 -F title='The title' --raw-field=body='The body'",
        "gh api --method POST 'repos/{owner}/{repo}/pulls' -f title='The title' -f body='The body'",
        f'curl -Bd \'{{"title":"The title","body":"The body"}}\' {PULLS}',
        f'curl -A agent -m 5 -d \'{{"title":"The title","body":"The body"}}\' {PULLS}',
        "curl https://git.example/api/v3/repos/acme/app/pulls "
        '-d \'{"title":"The title","body":"The body"}\'',
        'curl $API/repos/acme/app/pulls -d \'{"title":"The title","body":"The body"}\'',
        "$(which gh) pr create -R acme/app --title 'The title' --body 'The body'",
        "args=(--title 'The title' --body 'The body'); " + CREATE + ' "${args[@]}"',
    ],
)
def test_the_human_is_shown_the_exact_prose(command):
    result = decide(command)
    assert result.decision is Decision.ASK, result
    assert result.rules == ("human-pr-voice-approval",)
    assert "The title" in result.reason
    assert "The body" in result.reason


def test_every_pull_request_in_a_command_is_shown():
    result = decide(f"{CREATE} -t One -b First; {CREATE} -t Two -b Second")
    assert result.decision is Decision.ASK
    assert "First" in result.reason
    assert "Second" in result.reason


def test_a_loop_shows_a_pull_request_once():
    result = decide(f"for remote in one two; do {CREATE} -t T -b Same; done")
    assert result.decision is Decision.ASK
    assert result.reason.count("Same") == 1


def test_a_field_that_the_forge_ignores_cannot_replace_the_real_body():
    payload = '{"title": "T", "body": "Real", "description": "Decoy"}'
    result = decide(f"curl {PULLS} -d '{payload}'")
    assert "Real" in result.reason


def test_a_body_file_is_read(tmp_path):
    (tmp_path / "body.md").write_text("From the file", encoding="utf-8")
    for command in (
        f"{CREATE} -t T --body-file body.md",
        f"{CREATE} -t T --body-file=body.md",
        f"{CREATE} -t T -F body.md",
    ):
        result = decide(command, cwd=str(tmp_path))
        assert result.decision is Decision.ASK
        assert "From the file" in result.reason
    moved = decide(f"cd {tmp_path} && {CREATE} -t T -F body.md", cwd="/")
    assert "From the file" in moved.reason


def test_a_payload_file_is_read(tmp_path):
    (tmp_path / "pull.json").write_text('{"title": "T", "body": "From JSON"}', encoding="utf-8")
    result = decide(f"curl {PULLS} -d @pull.json", cwd=str(tmp_path))
    assert result.decision is Decision.ASK
    assert "From JSON" in result.reason


@pytest.mark.parametrize(
    "command",
    [
        CREATE,
        f"{CREATE} --fill",
        f"{CREATE} --fill --title T",
        f"{CREATE} --title T --body-file -",
        f"{CREATE} --title T --body-file missing.md",
        f"{CREATE} --title T --body-file=missing.md",
        f'{CREATE} --title T --body "$BODY"',
        f'{CREATE} --title T --body "$(cat body.md)"',
        "gh pr create -R acme/app --title 'unclosed",
        f"make-json | curl -X POST {PULLS} -d @-",
        f"curl {PULLS} -d 'not json'",
        f'curl {PULLS} -d "$PAYLOAD"',
        f"curl {PULLS} -K request.conf",
        f"{CREATE} --title T --body-file /dev/null --body Decoy",
        f"{CREATE} --title T --template pull.md",
        f"{CREATE} --title T --body \"$(printf 'a\\nb')\"",
        "gh api repos/acme/app/pulls --input -",
        "gh api repos/acme/app/pulls --input missing.json",
        "gh api repos/acme/app/pulls -f title=T -F body=@missing.md",
        'gh api repos/acme/app/pulls -f title=T -f body="$BODY"',
        "gh api graphql -f query='mutation { createPullRequest(input: {title: \"T\"}) { x } }'",
        "gh api graphql -F query=@missing.graphql",
        'gh api graphql -f query="$QUERY"',
        'gh api graphql -f query="mutation { $CHANGE }"',
    ],
)
def test_prose_that_cannot_be_read_is_refused(command, tmp_path):
    result = decide(command, cwd=str(tmp_path))
    assert result.decision is Decision.DENY, result
    assert result.rules == ("human-pr-voice-approval",)


def test_a_body_file_written_by_the_same_command_is_refused(tmp_path):
    """The file on disk now is not the text that the command will publish."""

    (tmp_path / "body.md").write_text("Old text", encoding="utf-8")
    (tmp_path / "link.md").symlink_to("body.md")
    for change in (
        "echo new > body.md",
        f"echo new > {tmp_path}/body.md",
        "echo new > link.md",
        "sed -i s/Old/New/ body.md",
    ):
        result = decide(f"{change}; {CREATE} -t T -F body.md", cwd=str(tmp_path))
        assert result.decision is Decision.DENY
        assert "human-pr-voice-approval" in result.rules


@pytest.mark.parametrize(
    "command",
    [
        "gh pr view 5 -R acme/app --json title,body",
        "gh pr list -R acme/app",
        "gh pr create --help",
        "gh pr edit 5 -R acme/app --add-label bug",
        "git commit -m 'explain gh pr create --title'",
        "cat > notes.md <<'EOF'\ngh pr create --title T --body B\nEOF",
        f"curl {PULLS}",
        f'curl -X PATCH {PULLS}/5 -d \'{{"state":"closed"}}\'',
        "gh api repos/acme/app/pulls",
        "gh api -X GET repos/acme/app/pulls -f state=open",
        "gh api -X PATCH repos/acme/app/pulls/5 -f state=closed",
        "gh api repos/acme/app/pulls/5/files --jq '.[].filename'",
        "gh api graphql -f query='{ viewer { login } }'",
        'gh api graphql -f query="query { repository(owner: \\"$OWNER\\") { id } }"',
        'text="{ user(login: \\"$NAME\\") { id } }"; gh api graphql -f query="$text"',
        f"curl -X PUT {PULLS}/5/merge",
    ],
)
def test_a_command_that_publishes_no_prose_is_allowed(command):
    assert decide(command).decision is Decision.ALLOW


def test_no_owner_is_personal_by_default():
    assert decide("gh pr create -R fizz/app -t T -b B").decision is Decision.ASK


def test_a_personal_owner_is_exempt(monkeypatch):
    monkeypatch.setenv("AGENT_GUARD_PERSONAL_GITHUB_OWNER", "Octocat")
    for target in ("octocat/app", "github.com/octocat/app", "https://github.com/octocat/app"):
        assert decide(f"gh pr create -R {target} -t T -b B").decision is Decision.ALLOW
    assert decide(f"{CREATE} -t T -b B").decision is Decision.ASK
    fields = "-f title=T -f body=B"
    assert decide(f"gh api repos/octocat/app/pulls {fields}").decision is Decision.ALLOW
    unreadable = '-f title=T -f body="$BODY"'
    assert decide(f"gh api repos/octocat/app/pulls {unreadable}").decision is Decision.ALLOW
    assert decide(f"gh api repos/acme/app/pulls {fields}").decision is Decision.ASK


@pytest.mark.parametrize(
    "command",
    [
        f"{CREATE} -t T -b 'add --repo octocat/app'",
        f"echo --repo octocat/app; {CREATE} -t T -b B",
        "GH_REPO=acme/app gh pr create -t T -b B",
        # A variable that is not exported does not reach gh.
        "GH_REPO=octocat/app; gh pr create -t T -b B",
        # Another argument that names a personal repository is not the target.
        "gh api -q repos/octocat/app/pulls repos/acme/app/pulls -f title=T -f body=B",
        "gh api --hostname git.example repos/octocat/app/pulls -f title=T -f body=B",
        f'curl https://api.github.com/repos/octocat/app/pulls {PULLS} -d \'{{"title":"T"}}\'',
        f'curl -d \'{{"title":"api.github.com/repos/octocat/app/pulls"}}\' {PULLS}',
        "gh pr create -t T -b B",
    ],
)
def test_the_exemption_reads_the_real_target(command, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_GUARD_PERSONAL_GITHUB_OWNER", "octocat")
    assert decide(command, cwd=str(tmp_path)).decision is Decision.ASK


def test_a_fork_of_someone_else_s_repository_is_not_personal(monkeypatch, tmp_path):
    """gh opens a fork's pull request in the upstream repository."""

    def git(*arguments):
        subprocess.run(["git", "-C", str(tmp_path), *arguments], check=True)  # noqa: S607

    monkeypatch.setenv("AGENT_GUARD_PERSONAL_GITHUB_OWNER", "octocat")
    git("init", "-q")
    git("remote", "add", "origin", "git@github.com:octocat/app.git")
    command = "gh pr create -t T -b B"
    assert decide(command, cwd=str(tmp_path)).decision is Decision.ALLOW
    git("remote", "add", "upstream", "https://github.com/acme/app.git")
    assert decide(command, cwd=str(tmp_path)).decision is Decision.ASK

# agent-guard

`agent-guard` is one safety policy for the tool calls of every coding agent.
An adapter for a harness turns each event into a small JSON request. The policy
answers `allow`, `ask` or `deny`. The rules live in one place, so each harness
does not need its own copy.

The core is Python 3.11 or later and has no dependencies.

## Harnesses

| Harness | Adapter in this repository |
| --- | --- |
| OpenCode V2 | Yes, in [`adapters/opencode`](adapters/opencode/README.md). Tested with 2.2.6. |
| Claude Code | Yes, in [`adapters/claude-code`](adapters/claude-code/README.md), with gaps in the retention rule. Tested with 2.1.355. |
| Codex, Gemini CLI, others | No. The protocol fits them, but nobody has written the adapter here. |

## Rules

`agent-guard rules` prints the names of the rules.

### no-self-approval

An agent cannot approve or deny its own gated action. The rule refuses:

- a program whose name ends in `approve`, such as `pr-voice-approve`, also when
  `bash`, `source` or `python` starts it;
- a request to an `/approve` or `/deny` route on the local computer;
- a write to an approval marker: a file that ends in `.approved`, `.granted` or
  `.denied`, or a state file with `approval` in its name and `approved` in its
  new content.

### human-pr-voice-approval

A human sees the exact title and body of a pull request before it is published.
The rule covers `gh pr create`, `gh pr edit`, and `gh api` or `curl` writes to
the pull-request endpoints of GitHub, GitLab and Bitbucket.

- The answer is `ask`. The reason has the exact text and its fingerprint. A human
  reads the text. Then the human approves the call or, when the harness shows no
  prompt, runs the command. The agent does not.
- The answer is `deny` when the policy cannot read the text. Examples are
  `--fill`, `--template`, standard input, an unknown variable, a body file that
  the same command writes, and a GraphQL request that creates or edits a pull
  request or that is only a variable.
- Set `AGENT_GUARD_PERSONAL_GITHUB_OWNER` to your own GitHub account to skip this
  rule for your own repositories. It is not set by default, so every repository
  gets the review. Without `--repo`, every remote of the checkout must belong to
  that account.

### no-ephemeral-artifacts

An agent cannot leave files in `/tmp`, `/private/tmp`, `$TMPDIR` or the macOS
temporary directory of the user. The rule covers the file tools. In shell
commands it covers redirections, `tee`, `touch`, `mkdir`, `cp`, `mv`, `ln`,
`install`, `rsync`, `dd`, `sed -i`, `perl -i`, downloads with `curl` and `wget`,
the output option of `pandoc`, and Python code on the command line that opens a
literal path. Relative paths, `..`, links and `$(mktemp)` count as the place
where the file really goes. Reading from these directories is allowed.

### no-secret-to-durable-memory

An agent cannot write a credential into a file that later sessions load:
`.claude/memory/`, `.claude/projects/*/memory/`, `.codex/memory/`,
`.codex/memories/`, `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md` and `GEMINI.md`.
The rule knows common key formats, private keys, and lines such as
`password: ...`. It reads new files, edits, the lines that a patch adds, and the
text of a shell command that writes to one of these files. A link to one of these
files counts too. Placeholders and references are allowed.

### one-retention-boundary-per-session

A harness sends the whole conversation with every model request. If you start on
a provider that keeps no data and then switch to one that does, every earlier
message goes with the switch. This rule stops that request.

- The first model request of a session sets its boundary: `zero-retention` or
  `retaining`. Later requests must stay on that side, in both directions. To
  change sides, start a new session.
- A request that the harness makes for itself, such as a title for the session,
  never sets the boundary. It can use a model that you did not choose. If it comes
  before the conversation, it goes only to a zero-retention model, so a session can
  stay without a title.
- A compaction can come before the conversation too, when the first message is too long
  for the model. On a zero-retention model it sets the boundary, because the session
  can end there. On a retaining model it is refused, and a shorter message in the same
  session does not help, because the long one is still there. Start a new session with
  a shorter message, or choose a model with a larger context. After the first answer,
  the same model can compact the session.
- A retaining model whose context is too small for the instructions and tools of the
  harness needs a compaction before every first message. It cannot start a session.
- A fork holds the messages of another session, and a subagent gets its prompt from
  one. If a session is zero-retention, so are its forks and its subagents. The forks and
  subagents of a retaining session choose their own side.
- When the harness cannot look up where a fork or a subagent comes from, a request to a
  retaining model is refused, unless the record shows that it comes from a retaining
  session. A zero-retention model still works.
- You say on which side each provider is. Put the names in
  `AGENT_GUARD_ZERO_RETENTION_PROVIDERS` and `AGENT_GUARD_RETAINING_PROVIDERS`,
  separated by commas. A name is the part before the slash in `provider/model`.
- Some providers sell models with different terms. List one model as
  `provider/model`, for example `opencode-go/kimi-k3`. The entry for a model comes
  before the entry for its provider.
- `openai`, `anthropic`, `google`, `xai`, `opencode` and
  `opencode-go` count as retaining until you list them, or one of their models, as
  zero-retention. Nothing counts as zero-retention until you list it. A name in
  both of your lists counts as retaining.
- **A provider that is on no list is refused**, also in a new session and also
  when it runs on your own computer. The message names the provider and the two
  settings.
- A file keeps the boundary and its time for each session ID. It never holds
  messages. It is `sessions.json` in `AGENT_GUARD_STATE_DIR`, or in
  `$XDG_STATE_HOME/agent-guard`, or in `~/.local/state/agent-guard`.
- **When this file cannot be read or written, every model request is refused.**
  The message names the file and says how to repair it. The policy never replaces
  a damaged file.
- The entry of a retaining session expires after 30 days. The entry of a
  zero-retention session stays until you delete it.

## How shell commands are read

The policy reads the programs that a command would run, not only its text. It
follows quotes, heredocs, pipes into a shell, `$(...)`, functions, variables,
arrays and loops that the command sets, and wrappers such as `env`, `sudo`,
`xargs`, `uv run` and `sh -c`. So `git commit -m "approve it"` is allowed, and
`tool=pr-voice-approve; $tool abc123` is refused. A command that is not complete
shell syntax gets a plain text check.

This is a policy check, not a sandbox. It stops an agent that takes a shortcut. It
does not stop a program that is built to get around it. It does not see:

- what a script file or a program does after it starts, also when an earlier part
  of the command wrote the script;
- a value that only the running shell knows, such as an exported variable;
- a name that the shell builds from braces, a wildcard or an alias;
- files that programs outside the lists above write, such as `tar` or `git clone`;
- the contents of a file that a command copies;
- a credential that is split over two calls;
- in Claude Code, the first prompt after a session is resumed with another model, when
  your lists tell the models of the provider apart, and some requests that have no
  event: its [adapter](adapters/claude-code/README.md) lists them;
- the answer of a zero-retention subagent that a retaining session called: it goes back
  to that session, and so to its provider;
- `/var/tmp`, and a plain `mktemp` that only makes an empty file;
- pull requests that another client publishes, such as `glab` or an HTTP library,
  pull requests that are edited through the issues endpoint of GitHub, an API address
  with `..` in it, and a `gh` command that `xargs` completes from standard input;
- changes to `agent-guard` itself, its settings or `sessions.json`.

## Protocol

`agent-guard check` reads one JSON object from standard input:

```json
{
  "version": 1,
  "harness": "opencode",
  "event": "pre_tool",
  "tool": "shell",
  "cwd": "/home/me/example",
  "input": {"command": "pr-voice-approve abc123"}
}
```

It prints one JSON object:

```json
{
  "decision": "deny",
  "reason": "Agents cannot approve or deny their own gated actions.",
  "rules": ["no-self-approval"]
}
```

`version`, `harness`, `event` and `tool` are required.

For `"event": "pre_tool"`:

- `cwd`: the directory where the tool starts. Relative paths begin there.
- `tool`: `shell`, `write`, `edit`, `patch` or `apply_patch`. Any other name is
  allowed, because no rule reads it. Map the names of your harness to these.
- `input.command`: the shell text, as one string. Required for `shell`.
- `input.path`: the file that a tool writes or edits.
- `input.patch_text`: a patch in the `*** Begin Patch` format. A file tool needs
  this or `input.path`.
- `input.content`: the new content of a write, or the new text of an edit.

For `"event": "model.request"`, sent before a request goes to a model:

- `tool`: `model`.
- `input.session_id`: the session. Required.
- `input.model`: `"provider/model"`, or an object with `providerID` and `id`.
  Required. Without the model name, only the entries for a provider count.
- `input.kind`: `primary` for the conversation, or the name of a request that the
  harness makes for itself, such as `title`. Without it, the request counts as the
  conversation.
- `input.source_session_ids`: for a fork or a subagent, a list of the sessions that it
  comes from, the nearest first: the source or the parent, then where that one comes
  from. Put `null` where the harness cannot look one up. Without this field, a fork or
  a subagent of a zero-retention session can go to a retaining model.
- `input.message_count`: optional. Send `0` only for an empty session, because
  `0` lets the session choose its boundary again. A fork or a subagent of a
  zero-retention session does not get that choice. Never send the messages.

The policy ignores fields that it does not know.

## Exit codes and failures

| Exit | Standard output | Meaning |
| --- | --- | --- |
| 0 | A decision | `allow` or `ask`. Read `decision` to tell them apart. |
| 1 | A decision | `deny` |
| 2 | Nothing | No decision. The reason is on standard error. |

An adapter must block the action when it gets no decision.

- **Bad JSON, a missing field or another protocol version**: exit 2.
- **A shell call without its command, or a file tool without a file**: exit 2. A
  harness that renames a field would otherwise look like harmless work.
- **An unknown event**: exit 2. A misspelled event would otherwise skip its rule.
- **A defect in a rule**: exit 2.
- **A session record that cannot be read or written**: `deny`.
- **A model request without a session or a provider**: `deny`.
- **A request to a retaining model, from a session that has no side and an unknown
  source**: `deny`.

## Try it

```sh
git clone https://github.com/fizz/agent-guard
printf '%s\n' '{"version":1,"harness":"manual","event":"pre_tool","tool":"shell","input":{"command":"pr-voice-approve abc123"}}' |
  PYTHONPATH=agent-guard/src python -m agent_guard.cli check
```

## Development

```sh
uv run --group dev pytest
uv run --group dev ruff check .
uv run --group dev ruff format --check .
uv run bun test adapters
```

An adapter only maps the events of its harness to this protocol, and maps the
decision back. Put a new one in `adapters/`. Behavior that belongs to one harness
stays in its adapter.

The version covers the protocol, the exit codes, the names of the rules and the
settings. A release that changes one of them in an incompatible way gets a new
major version. A minor version can refuse a command that an earlier one allowed.

## License

MIT

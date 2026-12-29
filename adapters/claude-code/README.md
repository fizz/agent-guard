# Claude Code adapter

This plugin connects Claude Code to the agent-guard policy. It needs Claude Code
2.1.345 or later and Python 3.11 or later. It was tested with Claude Code 2.1.355 on
macOS.

| Claude Code event | agent-guard event | What the plugin does |
| --- | --- | --- |
| `PreToolUse` | `pre_tool` | Checks every tool call before it runs. |
| `PreSkillShellCommand` | `pre_tool` | Checks a command that a skill runs while it loads. |
| `UserPromptSubmit` | `model.request` | Can stop a prompt before it goes to the model. |
| `PreCompact` | `model.request` | Can stop a compaction. |
| `PreModelSwitch` | `model.request` | Can stop a switch that you ask for, such as `/model`. |
| `PostToolBatch` | `model.request` | Can stop a turn before its next request. |
| `Stop` | `model.request` | Records the model of the turn. Warns when it was on the wrong side. |
| `SessionStart` | `model.request` for a resumed or forked session | Records the model and where a fork comes from. Warns when a session comes back on the wrong side. |
| `PostModelSwitch` | none | Records the model. |

On `deny`, Claude Code stops the action and shows the reason. On `ask`, it opens its
own approval prompt with the reason in it, also in auto mode and when a permission rule
allows the command. With `claude -p` nobody can answer, so `ask` refuses the call. On
`allow`, the plugin says nothing, and your permission settings decide as before.

If Python does not start, crashes or takes longer than 30 seconds, or if the policy cannot
read the event, Claude Code blocks the tool call, the prompt, the compaction, the model
switch or the next request. The hooks have `"onFailure": "block"` for that. `SessionStart`,
`PostModelSwitch` and `Stop` cannot block. A failure there only shows a message.

Read the next part before you rely on the session rule. It does not cover everything.

## What the session rule stops, and what it does not

It stops these before a request leaves your computer:

- a prompt or a compaction in a resumed session, when the provider is now on the other
  side;
- a prompt in a fork of a zero-retention session, when it would go to a provider that
  keeps data;
- a switch to a model on the other side with `/model` or the model picker;
- the next request of a turn or a subagent, when an event shows that it runs on a model
  on the other side.

Claude Code sends some requests without an event that can stop them, or without the name
of the model. These still go out:

- **The first prompt of a resumed session that now has another model**, for example with
  `claude --resume --model`, when your lists put single models of one provider on
  different sides. The prompt event does not name the model, so the plugin uses the last
  one it knows. The whole conversation goes to the new model. The plugin warns after
  that, and refuses the next prompt.
- **`/btw`, `/recap`, and the reply to a `!` command.** In a session that comes back on
  the wrong side, they send the conversation without a check. The plugin warns when you
  resume or fork such a session: close it. The setting
  `"respondToBashCommands": false` closes the gap for `!`.
- **The first request after Claude Code changes the model itself**, for example to a
  fallback model. The turn is stopped at its next tool call.
- **A subagent that you start yourself**, such as a skill with `context: fork` that you
  type as `/name`. It is stopped after its first tool calls. One that uses no tools is
  never stopped.
- **The small requests that Claude Code makes for itself**, such as the title of a
  session or the summary of a web page. They can use another model. When the plugin
  refuses the first prompt, the title request does not leave either.
- **A provider that no variable shows**, such as a proxy or a gateway sign-in.

### Subagents

`Agent`, `Workflow` and `Skill` can start agents, and the call does not say on which
model. When your lists name single models of the provider, the plugin refuses these tools
in a zero-retention session. That includes skills that start no agent, because the call
looks the same. To use them, give every agent one model that keeps nothing. Use its full
ID, and list the same ID:

```json
{
  "env": {
    "AGENT_GUARD_ZERO_RETENTION_PROVIDERS": "bedrock/MODEL-ID",
    "CLAUDE_CODE_SUBAGENT_MODEL": "MODEL-ID",
    "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"
  }
}
```

When your lists name only whole providers, agents work as before.

### Forks

A fork is a new session that holds the messages of another one. `/branch` writes the
source into the new transcript, so a branch of a zero-retention session is zero-retention
too. `/fork` and `--fork-session` do not tell the plugin the source, so it does this:

- On a zero-retention provider, the fork works.
- On a provider that keeps data, the fork is refused when
  `AGENT_GUARD_ZERO_RETENTION_PROVIDERS` has an entry. That is also so when the source is
  a retaining session. Use `/branch` in that session.
- When that list is empty, the fork works, unless one of your sessions that still has a
  transcript is on record as zero-retention.
- When your lists name single models of the provider and no event has named the model,
  the fork is refused. `/branch` names it, and so does a change to another model with
  `/model`.

A session from before you turned the plugin on is treated like a fork without a source,
until it is on record.

## Install

Give the full path of a Python that is 3.11 or later:

```sh
claude plugin install agent-guard --marketplace fizz/agent-guard \
  --config python=/full/path/to/python3
```

On the Anthropic API, that is all. On another provider, or through a gateway, name it in
`~/.claude/settings.json` before the first prompt:

```json
{
  "env": {
    "AGENT_GUARD_ZERO_RETENTION_PROVIDERS": "bedrock"
  }
}
```

Start Claude Code again. Ask it to run `pr-voice-approve example`. The plugin refuses the
command. `git status` still works.

If every prompt is blocked, read the message. It says when the `python` option is missing
or its Python is too old. `claude plugin disable agent-guard@agent-guard` turns the plugin
off.

## Tools

| Tool | What the policy reads |
| --- | --- |
| `Bash`, `PowerShell`, `Monitor` | The command. |
| `Write`, `Edit`, `NotebookEdit` | The path and the new text. |
| MCP tools, and tools that this plugin does not know | A field named `command`, `cmd` or `commands` is a shell command. A field for a path, such as `path`, `file_path` or `destination`, is a written file when the tool has a field for new text, or a word such as `write` or `move` in its name. |

- The policy reads PowerShell as if it were a POSIX shell. It sees a program that the
  command names. It does not see the files that cmdlets such as `Set-Content` write.
- An MCP tool with other field names is not checked. Nor is a pull request that an MCP
  server opens.
- Claude Code offers Claude a scratchpad in the temporary directory. The rule
  `no-ephemeral-artifacts` refuses writes to it, so Claude uses the project.

## Providers

Claude Code does not tell a hook where it sends the conversation. The plugin reads the
variables that choose the provider:

| Variable | Name for your lists |
| --- | --- |
| none of these | `anthropic` |
| `CLAUDE_CODE_USE_BEDROCK` | `bedrock` |
| `CLAUDE_CODE_USE_MANTLE` | `mantle`, or `bedrock+mantle` when both are on |
| `CLAUDE_CODE_USE_VERTEX` | `vertex` |
| `CLAUDE_CODE_USE_FOUNDRY` | `foundry` |
| `CLAUDE_CODE_USE_ANTHROPIC_AWS` | `anthropic-aws` |
| `CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD` | `anthropic-google-cloud` |

When `ANTHROPIC_BASE_URL`, or the address variable of another provider, points to a host
that does not belong to the provider, the name is that host, for example
`gateway.example.com`.

`anthropic` counts as retaining until you list it as zero-retention. The other names are
on no list, so the plugin refuses every prompt until you add them.

You can also list one model, for example `bedrock/us.anthropic.claude-opus-5-5`. Use the
exact model ID that `/status` shows, without `[1m]`. A model that matches no entry gets the
side of its provider. So an ID with a mistake in it can put a model on the wrong side.

## Lists of single models

In a new session of `claude -p`, or after `/clear`, no event names the model of the first
prompt. If your lists name single models of the provider, the session gets its side at
the end of the first tool calls or of the first turn.

## Limits

- Settings can turn every hook off: `disableAllHooks`, also in a project that you trust,
  and `claude --bare`. In some setups, a Claude Code mod that you install can approve a
  call that a hook refused.
- Commands that you type yourself after `!` are not tool calls. The plugin does not check
  them.
- Each tool call starts Python twice. That takes about 0.1 seconds.
- The plugin keeps a few small files per session in `~/.claude/plugins/data`: the name of
  its model, the IDs of the sessions that it comes from, and whether it is on record.
  The session record of the policy is described in the main README. None of them holds
  messages.

## Settings

| Setting | Use |
| --- | --- |
| Plugin option `python` | The Python that runs the policy. Required. |
| `AGENT_GUARD_ZERO_RETENTION_PROVIDERS` | The providers, or single models as `provider/model`, that keep no data, separated by commas. |
| `AGENT_GUARD_RETAINING_PROVIDERS` | More providers or models that keep data, separated by commas. |

Put the variables in the `env` block of `~/.claude/settings.json`. The
[main README](../../README.md) describes the settings of the rules.

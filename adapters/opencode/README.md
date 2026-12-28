# OpenCode adapter

This plugin connects OpenCode V2 to the agent-guard policy. It was tested with
OpenCode 2.2.6.

| OpenCode hook | agent-guard event | What it covers |
| --- | --- | --- |
| `tool.hook("execute.before")` | `pre_tool` | every tool call, before it runs |
| `session.hook("model.request")` | `model.request` | every request to a model: the conversation, its title and its compaction |

The plugin stops the action on `deny` and on `ask`. It does not open an approval
prompt, so after `ask` the human runs the command.

Before each model request the plugin asks OpenCode where the session comes from. A
fork and a subagent have a session of their own. If they come from a zero-retention
session, they stay zero-retention. When such a session calls a subagent whose own model
keeps data, that request is refused and the parent gets the error. A session on a hosted
model can call a subagent on a local one. The answer of the subagent goes back to the
hosted model.

The plugin fails closed. If Python does not start, or if the policy gives no
decision, OpenCode stops the action and shows the error. If OpenCode cannot look up
where a session without a recorded side comes from, it goes only to a zero-retention
model.

A model that keeps data needs room for the prompt and the tools of OpenCode. If it has
too little, OpenCode asks for a compaction before the first message, and the policy
refuses it. With OpenCode 2.2.6 and nothing added to it, contexts of 20000 and of 32768
tokens were too small. 24000, 31000 and 34000 were enough. From 32000 tokens up,
OpenCode keeps 16000 of them free, so 32768 leaves less room than 31000. Your own
instructions and tools take more.

A fork of a long session can meet the same refusal. Send its first message to a model
with a larger context. After that, the smaller model works again.

## Install

You need Python 3.11 or later. Link the plugin, so that an update of the
repository takes effect at the next start of OpenCode:

```sh
git clone https://github.com/fizz/agent-guard ~/src/agent-guard
mkdir -p ~/.config/opencode/plugins
ln -s ~/src/agent-guard/adapters/opencode/agent-guard.ts \
  ~/.config/opencode/plugins/agent-guard.ts
```

Name the providers that you use before the first start. OpenCode shows the name
before the slash in `provider/model`. A provider that is on no list is refused.
The plans of OpenCode itself, `opencode` and `opencode-go`, count as providers that
keep data, because some of their models do. List the models that you checked, for
example `opencode-go/kimi-k3`:

```sh
opencode service set env AGENT_GUARD_ZERO_RETENTION_PROVIDERS my-local-model
opencode service set env AGENT_GUARD_RETAINING_PROVIDERS my-hosted-model
opencode service restart
```

Then ask it to run `pr-voice-approve example`. The plugin
refuses the command. `git status` still works.

## Settings

OpenCode V2 runs the plugin in a background service. Set these with
`opencode service set env NAME VALUE`, then run `opencode service restart`. For
`opencode run --standalone`, export them in the shell instead.

| Variable | Use |
| --- | --- |
| `AGENT_GUARD_ZERO_RETENTION_PROVIDERS` | The providers, or single models as `provider/model`, that keep no data, separated by commas. |
| `AGENT_GUARD_RETAINING_PROVIDERS` | More providers or models that keep data, separated by commas. |
| `AGENT_GUARD_PYTHON` | The Python to run. The default is `python`. |
| `AGENT_GUARD_ROOT` | The path of this repository. Only a copied plugin needs it. |

The [main README](../../README.md) describes the settings of the rules.

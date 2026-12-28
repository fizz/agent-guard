# OpenCode adapter

This plugin connects OpenCode V2 to the agent-guard policy. It was tested with
OpenCode 2.2.6.

| OpenCode hook | agent-guard event | What it covers |
| --- | --- | --- |
| `tool.hook("execute.before")` | `pre_tool` | every tool call, before it runs |
| `session.hook("model.request")` | `model.request` | every request to a model: the conversation, its title and its compaction |

The plugin stops the action on `deny` and on `ask`. It does not open an approval
prompt, so after `ask` the human runs the command.

The plugin fails closed. If Python does not start, or if the policy gives no
decision, OpenCode stops the action and shows the error.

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
before the slash in `provider/model`. A provider that is on no list is refused:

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
| `AGENT_GUARD_ZERO_RETENTION_PROVIDERS` | The providers that keep no data, separated by commas. |
| `AGENT_GUARD_RETAINING_PROVIDERS` | More providers that keep data, separated by commas. |
| `AGENT_GUARD_PYTHON` | The Python to run. The default is `python`. |
| `AGENT_GUARD_ROOT` | The path of this repository. Only a copied plugin needs it. |

The [main README](../../README.md) describes the settings of the rules.

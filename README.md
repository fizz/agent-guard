# agent-guard

`agent-guard` is a small, harness-neutral policy core for coding agents.  Claude
Code hooks, OpenCode plugins, Codex plugins, Gemini CLI hooks, and DeepSeek
Harness extensions can each translate their tool events into one compact JSON
request, then apply the same policy decision.

The first release deliberately contains only rules that are safe to enforce
everywhere:

- agents cannot approve their own gated actions;
- agents cannot put artifacts in `/tmp` as a substitute for a real project
  location;
- agents cannot copy credential-shaped values into durable agent-memory files.

## Protocol

Send one JSON object on standard input:

```json
{
  "version": 1,
  "harness": "opencode",
  "event": "pre_tool",
  "tool": "shell",
  "cwd": "/Users/fizz/Sites/example",
  "input": {"command": "pr-voice-approve abc123"}
}
```

`agent-guard check` returns one JSON object:

```json
{
  "decision": "deny",
  "reason": "Agents cannot approve their own gated actions.",
  "rules": ["no-self-approval"]
}
```

The stable contract is intentionally small:

- `event`: currently `pre_tool`
- `tool`: `shell`, `write`, `edit`, `patch`, or `mcp`
- `input.command`: shell text, when `tool` is `shell`
- `input.path`: destination path, when a tool writes or edits a file
- `input.content`: proposed file content when available

Unknown fields are preserved by adapters but ignored by this policy core.

## Local use

```zsh
python3 -m unittest discover -s tests -v
printf '%s\n' '{"version":1,"harness":"manual","event":"pre_tool","tool":"shell","input":{"command":"pr-voice-approve abc123"}}' | \
  PYTHONPATH=src python3 -m agent_guard.cli check
```

Adapters belong in separate packages or directories.  They should only map a
harness event to this protocol and map `allow` / `ask` / `deny` back to the
harness.  Lifecycle niceties such as Claude's compact hooks or DeepSeek's
turn-retry behavior stay harness-specific.


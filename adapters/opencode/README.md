# OpenCode adapter

This local plugin targets OpenCode V2 (including the installed `v2.2.5` server). It converts `bash`, `write`,
`edit`, and `apply_patch` calls to the core JSON contract before they run.

It fails closed if the core cannot run: a broken safety plugin must be loud,
not silently become allow-all. Set `AGENT_GUARD_PYTHON` only when `python3` is
not the Python that should run the core.

Install it as a symlink so repo updates take effect at next OpenCode start:

```zsh
mkdir -p ~/.config/opencode/plugins
ln -s ~/Sites/agent-guard/adapters/opencode/agent-guard.ts \
  ~/.config/opencode/plugins/agent-guard.ts
```

Restart OpenCode, then ask it to run `pr-voice-approve example`: the command
should be denied before it runs. `git status` should continue normally.

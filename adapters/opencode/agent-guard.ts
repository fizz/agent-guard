/** OpenCode V2 adapter for the harness-neutral agent-guard policy core. */

type GuardResult = { decision: "allow" | "ask" | "deny"; reason?: string; rules?: string[] }

const projectRoot = new URL("../..", import.meta.url).pathname
const text = (value: unknown): string => (typeof value === "string" ? value : "")

function requestFor(event: any, fallbackCwd: string) {
  const input = (event.input ?? {}) as Record<string, unknown>
  return {
    version: 1,
    harness: "opencode",
    event: "pre_tool",
    tool: event.tool === "bash" ? "shell" : text(event.tool),
    cwd: text(event.cwd) || fallbackCwd,
    input: {
      command: text(input.command),
      path: text(input.filePath),
      content: text(input.content),
      patch_text: text(input.patchText),
    },
    metadata: {
      session_id: text(event.sessionID),
      tool_call_id: text(event.callID) || text(event.id),
      opencode_tool: text(event.tool),
    },
  }
}

async function evaluate(request: object): Promise<GuardResult> {
  const python = process.env.AGENT_GUARD_PYTHON ?? "python3"
  const child = Bun.spawn([python, "-m", "agent_guard.cli", "check"], {
    cwd: projectRoot,
    env: { ...process.env, PYTHONPATH: `${projectRoot}/src` },
    stdin: new Blob([JSON.stringify(request)]),
    stdout: "pipe",
    stderr: "pipe",
  })
  const [exitCode, stdout, stderr] = await Promise.all([
    child.exited,
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
  ])
  let result: GuardResult | undefined
  try { result = JSON.parse(stdout) as GuardResult } catch { /* handled below */ }
  if (!result || (exitCode !== 0 && exitCode !== 1)) {
    throw new Error(`agent-guard could not evaluate this action: ${stderr.trim() || stdout.trim() || `exit ${exitCode}`}`)
  }
  return result
}

// Do not import Plugin.define here. OpenCode's loose-file loader validates this
// exported object before resolving package dependencies.
export default {
  id: "agent-guard",
  async setup(ctx: any) {
    await ctx.tool.hook("execute.before", async (event) => {
      const result = await evaluate(requestFor(event, ctx.location.directory))
    if (result.decision === "deny") {
      const rules = result.rules?.length ? ` [${result.rules.join(", ")}]` : ""
      throw new Error(`agent-guard blocked this action${rules}: ${result.reason ?? "policy denied it"}`)
    }
    if (result.decision === "ask") {
      throw new Error(`agent-guard requires approval: ${result.reason ?? "policy requires confirmation"}`)
    }
    })
  },
}

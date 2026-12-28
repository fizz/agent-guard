/** OpenCode V2 adapter for the harness-neutral agent-guard policy core. */

import { resolve } from "node:path"

type GuardResult = { decision: "allow" | "ask" | "deny"; reason?: string; rules?: string[] }

// A symlinked plugin finds the repository from its own location. A copied one
// cannot, so AGENT_GUARD_ROOT names the checkout.
const projectRoot = process.env.AGENT_GUARD_ROOT ?? Bun.fileURLToPath(new URL("../..", import.meta.url))
const decisions = ["allow", "ask", "deny"]
const text = (value: unknown): string => (typeof value === "string" ? value : "")

function requestFor(event: any, fallbackCwd: string) {
  const input = (event.input ?? {}) as Record<string, unknown>
  const start = text(event.cwd) || fallbackCwd
  // The shell tool can start in another directory. The policy expands a "~".
  const workdir = text(input.workdir)
  return {
    version: 1,
    harness: "opencode",
    event: "pre_tool",
    tool: event.tool === "bash" ? "shell" : text(event.tool),
    cwd: workdir.startsWith("~") ? workdir : resolve(start, workdir),
    input: {
      command: text(input.command),
      // OpenCode 2.2.6 sends "path". Earlier versions sent "filePath".
      path: text(input.path) || text(input.filePath),
      content: text(input.content) || text(input.newString),
      patch_text: text(input.patchText),
    },
    metadata: {
      session_id: text(event.sessionID),
      tool_call_id: text(event.callID) || text(event.id),
      opencode_tool: text(event.tool),
    },
  }
}

/**
 * The request a model is about to receive. OpenCode sends the whole
 * conversation with every model request, so this must run before any bytes leave
 * the computer. A tool hook would run after a disclosure, not before it.
 *
 * The "model.request" hook covers every kind of request: the conversation, its
 * title, its compaction and generated text. The "context" hook covers only the
 * first. The event has no messages, and none are needed. The content that a
 * retention policy protects must not pass through the guard that protects it.
 */
function modelRequestFor(event: any, fallbackCwd: string) {
  return {
    version: 1,
    harness: "opencode",
    event: "model.request",
    tool: "model",
    cwd: text(event.cwd) || fallbackCwd,
    input: {
      session_id: text(event.sessionID),
      model: event.model ?? "",
      // "primary" is the conversation. OpenCode picks the model of the others itself.
      kind: text(event.kind),
    },
    metadata: {
      agent: text(event.agent),
    },
  }
}

function enforce(result: GuardResult, blocked: string): void {
  if (result.decision === "deny") {
    const rules = result.rules?.length ? ` [${result.rules.join(", ")}]` : ""
    throw new Error(`agent-guard blocked ${blocked}${rules}: ${result.reason ?? "policy denied it"}`)
  }
  if (result.decision === "ask") {
    throw new Error(`agent-guard requires approval: ${result.reason ?? "policy requires confirmation"}`)
  }
  if (result.reason) console.warn(`agent-guard: ${result.reason}`)
}

async function evaluate(request: object): Promise<GuardResult> {
  const python = process.env.AGENT_GUARD_PYTHON ?? "python"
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
  if (!result || !decisions.includes(result.decision) || (exitCode !== 0 && exitCode !== 1)) {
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
      enforce(await evaluate(requestFor(event, ctx.location.directory)), "this action")
    })
    await ctx.session.hook("model.request", async (event) => {
      enforce(await evaluate(modelRequestFor(event, ctx.location.directory)), "this request")
    })
  },
}

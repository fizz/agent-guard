/** Drives the plugin the way OpenCode does, against the real policy. */

import { afterAll, beforeAll, expect, test } from "bun:test"
import { mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"

import plugin from "./agent-guard.ts"

const PROJECT = "/srv/app"
const hooks: Record<string, (event: object) => Promise<void>> = {}
// What OpenCode knows about a session. A session that is not here has no source.
const sessions: Record<string, object> = {
  child: { parentID: "parent" },
  "local-child": { parentID: "hosted-parent" },
  fork: { fork: { sessionID: "unused" } },
  unused: { fork: { sessionID: "source" } },
  orphan: { fork: { sessionID: "deleted" } },
  lost: { fork: { sessionID: "deleted-unused" } },
}
const get = async ({ sessionID }: { sessionID: string }) => {
  if (sessionID.startsWith("deleted")) throw new Error("SessionNotFoundError")
  if (sessionID === "renamed") return { data: { id: sessionID, parentID: "parent" } }
  return { id: sessionID, ...sessions[sessionID] }
}
const state = mkdtempSync(join(tmpdir(), "agent-guard-"))

beforeAll(async () => {
  process.env.AGENT_GUARD_STATE_DIR = state
  process.env.AGENT_GUARD_ZERO_RETENTION_PROVIDERS = "local,opencode-go/kimi-k3"
  delete process.env.AGENT_GUARD_RETAINING_PROVIDERS
  const hook = async (name: string, run: (event: object) => Promise<void>) => { hooks[name] = run }
  await plugin.setup({ location: { directory: PROJECT }, tool: { hook }, session: { hook, get } })
})

afterAll(() => rmSync(state, { recursive: true }))

const tool = (name: string, input: object) => hooks["execute.before"]({ tool: name, sessionID: "s1", input })
const model = (sessionID: string, providerID: string, id = "m1", kind = "primary") =>
  hooks["model.request"]({ sessionID, kind, model: { id, providerID } })

test("harmless work goes through", async () => {
  await tool("shell", { command: "git status --short" })
  await tool("write", { path: `${PROJECT}/notes.md`, content: "x" })
  await tool("read", { path: "/tmp/notes.md" })
})

test("a refused command stops the tool, with the rule in the message", async () => {
  await expect(tool("shell", { command: "pr-voice-approve abc123" })).rejects.toThrow("no-self-approval")
  await expect(tool("bash", { command: "pr-voice-approve abc123" })).rejects.toThrow("no-self-approval")
})

test("the shell tool's own directory counts", async () => {
  const command = "echo x > report.md"
  await tool("shell", { command, workdir: "docs" })
  await expect(tool("shell", { command, workdir: "/tmp" })).rejects.toThrow("no-ephemeral-artifacts")
  await expect(tool("shell", { command, workdir: "../../tmp" })).rejects.toThrow("no-ephemeral-artifacts")
  await expect(tool("shell", { command, workdir: "~/../../tmp" })).rejects.toThrow("no-ephemeral-artifacts")
})

test("both names of the path field are read", async () => {
  for (const field of ["path", "filePath"]) {
    await expect(tool("write", { [field]: "/tmp/a.md", content: "x" })).rejects.toThrow("no-ephemeral-artifacts")
  }
})

test("a credential inside an edit is read", async () => {
  const newString = "key AKIA" + "IOSFODNN7EXAMPLE"
  const edit = { path: `${PROJECT}/CLAUDE.md`, oldString: "a", newString }
  await expect(tool("edit", edit)).rejects.toThrow("no-secret-to-durable-memory")
})

test("a tool call without the fields that the policy reads is stopped", async () => {
  await expect(tool("write", { target: "/tmp/a.md" })).rejects.toThrow("could not evaluate")
  await expect(tool("shell", { script: "ls" })).rejects.toThrow("could not evaluate")
})

test("a pull request stops and shows its text", async () => {
  const command = "gh pr create -R acme/app --title 'The title' --body 'The body'"
  await expect(tool("shell", { command })).rejects.toThrow("The body")
})

test("a session stays with one kind of provider", async () => {
  await model("s1", "local")
  await model("s1", "local")
  await expect(model("s1", "openai")).rejects.toThrow("one-retention-boundary-per-session")
  await model("s2", "openai")
  await expect(model("s3", "unknown")).rejects.toThrow("AGENT_GUARD_ZERO_RETENTION_PROVIDERS")
})

test("two models of one provider can be on different sides", async () => {
  await model("s4", "opencode-go", "kimi-k3")
  await expect(model("s4", "opencode-go", "grok-4.7")).rejects.toThrow("opencode-go/grok-4.7")
})

test("a title that comes first does not send the first message to a provider that keeps it", async () => {
  await expect(model("s5", "opencode-go", "gpt-6-luna", "title")).rejects.toThrow("title")
  await model("s5", "opencode-go", "kimi-k3")
})

test("a compaction that comes first sets the side", async () => {
  await model("s6", "local", "m1", "compaction")
  await expect(model("s6", "openai")).rejects.toThrow("zero-retention")
})

test("a subagent stays on the side of its parent", async () => {
  await model("parent", "local")
  await expect(model("child", "openai")).rejects.toThrow("subagent")
  await model("child", "local")
})

test("a fork stays on the side of its source, also through a fork that nobody used", async () => {
  await model("source", "local")
  await expect(model("fork", "openai")).rejects.toThrow("comes from a session")
  await model("fork", "local")
})

test("a fork of a deleted session uses the side that the record still has", async () => {
  writeFileSync(join(state, "sessions.json"), JSON.stringify({ deleted: { boundary: "zero-retention", set_at: 1 } }))
  await expect(model("orphan", "openai")).rejects.toThrow("zero-retention")
  await model("orphan", "local")
})

test("a subagent of a session that keeps data can use a model that keeps nothing", async () => {
  await model("hosted-parent", "openai")
  await model("local-child", "local")
  await expect(model("local-child", "openai")).rejects.toThrow("zero-retention")
})

test("a session whose sources cannot be looked up goes only to a model that keeps nothing", async () => {
  for (const id of ["lost", "deleted-itself", "renamed"]) {
    await expect(model(id, "openai")).rejects.toThrow("cannot find out")
    await model(id, "local")
  }
})

test("a damaged session record stops the request", async () => {
  writeFileSync(join(state, "sessions.json"), "{")
  await expect(model("s1", "local")).rejects.toThrow("sessions.json")
})

test("a Python that does not start stops the action", async () => {
  process.env.AGENT_GUARD_PYTHON = "/nonexistent/python"
  await expect(tool("shell", { command: "ls" })).rejects.toThrow()
  delete process.env.AGENT_GUARD_PYTHON
})

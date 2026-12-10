// Keep a session from delegating into its own server or an incompatible resource claim.
import { execFile } from "node:child_process"
import { isAbsolute, resolve } from "node:path"
import { promisify } from "node:util"

const run = promisify(execFile)

export async function routes() {
  const root = process.env.ATRIUM_ROOT
  if (!root || !isAbsolute(root)) throw new Error("Atrium repository path is unavailable.")
  const { stdout } = await run(resolve(root, ".venv-cluster/Scripts/python.exe"),
    [resolve(root, "scripts/cluster-admin.py"), "status"],
    { cwd: root, windowsHide: true, timeout: 30_000, maxBuffer: 2 * 1024 * 1024 })
  return JSON.parse(stdout)
}

export function aliasName(value) {
  return typeof value === "string" ? value.replace(/^atrium\//, "") : ""
}

export function conflict(snapshot, sourceAlias, targetAlias) {
  const aliases = snapshot.aliases || {}
  const deployments = snapshot.deployments || {}
  const source = aliases[aliasName(sourceAlias)]
  const target = aliases[aliasName(targetAlias)]
  if (!source || !target) return null
  for (const fromName of [source.deployment, ...(source.alternates || [])]) {
    const from = deployments[fromName]
    if (!from) continue
    for (const toName of [target.deployment, ...(target.alternates || [])]) {
      const to = deployments[toName]
      if (!to) continue
      if (fromName === toName) return "The target alias uses this session's model server."
      if (from.resource_group === to.resource_group) return "The target alias needs this session's occupied resource group."
      if (from.node === to.node && (from.exclusive_node || to.exclusive_node)) {
        return "The target alias conflicts with a whole-machine resource claim."
      }
    }
  }
  return null
}

export default {
  id: "atrium.routing-guard",
  async setup(ctx) {
    await ctx.permission.hook("evaluate", async (event) => {
      if (event.action !== "subagent" && event.action !== "task") return
      const session = await ctx.session.get({ sessionID: event.sessionID })
      const current = session.model?.id
      if (!current) return
      const snapshot = await routes()
      for (const target of event.resources || []) {
        const reason = conflict(snapshot, current, target)
        if (!reason) continue
        event.effect = "deny"
        event.message = reason + " Choose a model on another available machine."
        return
      }
    })
  },
}

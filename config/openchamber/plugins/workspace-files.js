import { fileURLToPath } from "node:url"
import { readFileSync, realpathSync } from "node:fs"
// File moves and deletes for local OpenChamber sessions. The session directory is
// the boundary; neither operation accepts an absolute path or `..` component.
import { lstat, readdir, realpath, rename, rm } from "node:fs/promises"
import { isAbsolute, relative, resolve, sep } from "node:path"

function inside(root, path) {
  const offset = relative(root, path)
  return offset !== "" && offset !== ".." && !offset.startsWith(`..${sep}`) && !isAbsolute(offset)
}

// Optional local paths are application state, not portable source defaults.
export function protectedRoots(config) {
  const paths = config?.protectedRoots || []
  if (!Array.isArray(paths) || paths.some((path) => typeof path !== "string" || !isAbsolute(path))) {
    throw new Error("workspace-protection.json needs an array of absolute protectedRoots")
  }
  return paths.map((path) => resolve(path))
}

let localProtection = {}
try { localProtection = JSON.parse(readFileSync(new URL("../../../custom/workspace-protection.json", import.meta.url), "utf8")) }
catch (error) { if (error.code !== "ENOENT") throw error }
const protectedToolRoots = [
  fileURLToPath(new URL(".", import.meta.url)),
  ...(process.env.ATRIUM_ROOT ? [resolve(process.env.ATRIUM_ROOT, "config/openchamber")] : []),
  ...protectedRoots(localProtection),
].map((path) => {
  // Windows short names and junction spellings must protect the same files.
  let ancestor = resolve(path)
  while (true) {
    try { return resolve(realpathSync.native(ancestor), relative(ancestor, path)) }
    catch (error) {
      if (error.code !== "ENOENT") throw error
      const parent = resolve(ancestor, "..")
      if (parent === ancestor) throw error
      ancestor = parent
    }
  }
})

function protectedToolPath(path) {
  return protectedToolRoots.some((root) => relative(root, path) === "" || inside(root, path) || inside(path, root))
}

function inputPath(root, value) {
  if (typeof value !== "string" || !value || isAbsolute(value) || /[:\0]/.test(value)) {
    throw new Error("Use a relative path inside this workspace.")
  }
  const parts = value.split(/[\\/]/)
  if (parts.some((part) => !part || part === "." || part === ".." || /[. ]$/.test(part))) {
    throw new Error("Path must name a workspace item without parent traversal.")
  }
  const path = resolve(root, ...parts)
  if (!inside(root, path)) throw new Error("Cannot operate on the workspace root or its parents.")
  return path
}

export async function editAllowedWithinWorkspace(root, value) {
  if (typeof value !== "string" || !value || /\0/.test(value)) return false
  const path = isAbsolute(value) ? resolve(value) : resolve(root, value)
  if (!inside(root, path)) return false
  const actualRoot = await realpath(root)
  let ancestor = path
  while (true) {
    try {
      const info = await lstat(ancestor)
      if (info.isSymbolicLink()) return false
      const actual = await realpath(ancestor)
      return !protectedToolPath(resolve(actual, relative(ancestor, path))) && (actual === actualRoot || inside(actualRoot, actual))
    } catch (error) {
      if (error.code !== "ENOENT") throw error
      const parent = resolve(ancestor, "..")
      if (parent === ancestor) return false
      ancestor = parent
    }
  }
}

async function checkedPath(root, value, mustExist) {
  const path = inputPath(root, value)
  if (protectedToolPath(path)) throw new Error("Path is protected tool infrastructure.")
  const actualRoot = await realpath(root)
  const parent = resolve(path, "..")
  const actualParent = await realpath(parent)
  if (protectedToolPath(resolve(actualParent, relative(resolve(path, ".."), path)))) throw new Error("Path is protected tool infrastructure.")
  if (actualParent !== actualRoot && !inside(actualRoot, actualParent)) {
    throw new Error("Path crosses outside the workspace.")
  }
  if (mustExist) {
    const info = await lstat(path)
    if (info.isSymbolicLink()) throw new Error("Symlink or junction targets are not accepted.")
  }
  return path
}

async function rejectLinksInTree(path) {
  const info = await lstat(path)
  if (info.isSymbolicLink()) throw new Error("Directory contains a symlink or junction.")
  if (!info.isDirectory()) return
  for (const entry of await readdir(path)) await rejectLinksInTree(resolve(path, entry))
}

export async function deleteWithinWorkspace(root, target) {
  const path = await checkedPath(root, target, true)
  await rejectLinksInTree(path)
  await rm(path, { recursive: true, force: false })
  return `Deleted ${target}`
}

export async function moveWithinWorkspace(root, source, destination) {
  const from = await checkedPath(root, source, true)
  const to = await checkedPath(root, destination, false)
  if (from === to || inside(from, to)) throw new Error("Cannot move a directory into itself.")
  try {
    await lstat(to)
    throw new Error("Destination already exists.")
  } catch (error) {
    if (error.code !== "ENOENT") throw error
  }
  await rename(from, to)
  return `Moved ${source} to ${destination}`
}

export default {
  id: "atrium.workspace-files",
  async setup(ctx) {
    await ctx.permission.hook("evaluate", async (event) => {
      if (event.action !== "edit") return
      const session = await ctx.session.get({ sessionID: event.sessionID })
      for (const path of event.resources) {
        if (await editAllowedWithinWorkspace(session.location.directory, path)) continue
        event.effect = "deny"
        event.message = "File edits must stay inside this session's workspace."
        return
      }
    })
    await ctx.tool.transform((editor) => {
      editor.namespace({ name: "workspace", description: "Move or delete files within this session's workspace" })
      editor.add({
        name: "delete",
        description: "Delete a file or directory inside this session's workspace. Use a relative path. The workspace root and anything outside it are blocked.",
        input: { type: "object", properties: { path: { type: "string" } }, required: ["path"], additionalProperties: false },
        options: { namespace: "workspace", codemode: false },
        execute: async (input, context) => {
          const session = await ctx.session.get({ sessionID: context.sessionID })
          return { content: await deleteWithinWorkspace(session.location.directory, input.path) }
        },
      })
      editor.add({
        name: "move",
        description: "Move or rename a file or directory inside this session's workspace. Use relative source and destination paths; the destination parent must exist.",
        input: { type: "object", properties: { source: { type: "string" }, destination: { type: "string" } }, required: ["source", "destination"], additionalProperties: false },
        options: { namespace: "workspace", codemode: false },
        execute: async (input, context) => {
          const session = await ctx.session.get({ sessionID: context.sessionID })
          return { content: await moveWithinWorkspace(session.location.directory, input.source, input.destination) }
        },
      })
    })
  },
}

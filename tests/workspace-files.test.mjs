import assert from "node:assert/strict"
import { mkdtemp, mkdir, readFile, symlink, writeFile, copyFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { pathToFileURL } from "node:url"
import { test } from "node:test"
import { deleteWithinWorkspace, editAllowedWithinWorkspace, moveWithinWorkspace, protectedRoots } from "../config/openchamber/plugins/workspace-files.js"

test("local protection config rejects malformed or relative roots", () => {
  assert.deepEqual(protectedRoots({}), [])
  assert.throws(() => protectedRoots({ protectedRoots: "bad" }), /absolute/)
  assert.throws(() => protectedRoots({ protectedRoots: ["relative/path"] }), /absolute/)
})

test("private protected paths survive extraction from source defaults", async (t) => {
  const base = await mkdtemp(join(tmpdir(), "atrium-protection-"))
  t.after(async () => { const { rm } = await import("node:fs/promises"); await rm(base, { recursive: true, force: true }) })
  const plugins = join(base, ".config", "opencode", "plugins")
  const workspace = join(base, "workspace")
  const protectedFolder = join(workspace, "tooling")
  await mkdir(plugins, { recursive: true })
  await mkdir(join(base, "custom"))
  await mkdir(protectedFolder, { recursive: true })
  await writeFile(join(protectedFolder, "keep.txt"), "safe")
  await writeFile(join(workspace, "normal.txt"), "normal")
  await writeFile(join(base, "custom", "workspace-protection.json"), JSON.stringify({ protectedRoots: [protectedFolder] }))
  const target = join(plugins, "workspace-files.mjs")
  await copyFile(new URL("../config/openchamber/plugins/workspace-files.js", import.meta.url), target)
  const tools = await import(pathToFileURL(target).href)
  assert.equal(await tools.editAllowedWithinWorkspace(workspace, "tooling/keep.txt"), false)
  assert.equal(await tools.editAllowedWithinWorkspace(workspace, "normal.txt"), true)
  await assert.rejects(() => tools.deleteWithinWorkspace(workspace, "tooling"), /protected/)
  await assert.rejects(() => tools.moveWithinWorkspace(workspace, "tooling", "moved"), /protected/)
  assert.equal(await readFile(join(protectedFolder, "keep.txt"), "utf8"), "safe")
})

test("moves and deletes only inside the session workspace", async (t) => {
  const base = await mkdtemp(join(tmpdir(), "atrium-file-tools-"))
  t.after(async () => { const { rm } = await import("node:fs/promises"); await rm(base, { recursive: true, force: true }) })
  const workspace = join(base, "workspace")
  const outside = join(base, "outside.txt")
  await mkdir(join(workspace, "nested"), { recursive: true })
  await writeFile(join(workspace, "nested", "before.txt"), "inside")
  await writeFile(outside, "outside")

  assert.equal(await editAllowedWithinWorkspace(workspace, "nested/before.txt"), true)
  assert.equal(await editAllowedWithinWorkspace(workspace, "nested/new.txt"), true)
  assert.equal(await editAllowedWithinWorkspace(workspace, "../outside.txt"), false)
  assert.equal(await editAllowedWithinWorkspace(workspace, outside), false)

  await moveWithinWorkspace(workspace, "nested/before.txt", "nested/after.txt")
  assert.equal(await readFile(join(workspace, "nested", "after.txt"), "utf8"), "inside")
  await moveWithinWorkspace(workspace, "nested", "renamed")
  assert.equal(await readFile(join(workspace, "renamed", "after.txt"), "utf8"), "inside")
  await assert.rejects(() => deleteWithinWorkspace(workspace, "../outside.txt"), /relative|traversal/)
  await assert.rejects(() => moveWithinWorkspace(workspace, "renamed/after.txt", "../outside.txt"), /relative|traversal/)
  await assert.rejects(() => deleteWithinWorkspace(workspace, "."), /traversal/)
  assert.equal(await readFile(outside, "utf8"), "outside")

  await deleteWithinWorkspace(workspace, "renamed")
  await assert.rejects(() => readFile(join(workspace, "renamed", "after.txt")), { code: "ENOENT" })
})

test("refuses a link leading out of the workspace", async (t) => {
  const base = await mkdtemp(join(tmpdir(), "atrium-file-links-"))
  t.after(async () => { const { rm } = await import("node:fs/promises"); await rm(base, { recursive: true, force: true }) })
  const workspace = join(base, "workspace")
  const outside = join(base, "outside")
  await mkdir(workspace)
  await mkdir(outside)
  await writeFile(join(outside, "keep.txt"), "safe")
  await symlink(outside, join(workspace, "link"), "junction")

  await assert.rejects(() => deleteWithinWorkspace(workspace, "link"), /Symlink|junction/)
  await assert.rejects(() => deleteWithinWorkspace(workspace, "link/keep.txt"), /outside/)
  assert.equal(await editAllowedWithinWorkspace(workspace, "link/keep.txt"), false)
  assert.equal(await readFile(join(outside, "keep.txt"), "utf8"), "safe")
})

import assert from "node:assert/strict"
import { mkdtemp, mkdir, readFile, symlink, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"
import { inputPath, outputPath } from "../config/openchamber/plugins/media.js"

test("image output remains a new PNG inside the session workspace", async (t) => {
  const base = await mkdtemp(join(tmpdir(), "atrium-media-"))
  t.after(async () => { const { rm } = await import("node:fs/promises"); await rm(base, { recursive: true, force: true }) })
  const workspace = join(base, "workspace")
  const outside = join(base, "outside")
  await mkdir(workspace)
  await mkdir(outside)
  await writeFile(join(outside, "keep.png"), "safe")
  await symlink(outside, join(workspace, "link"), "junction")

  assert.equal(await outputPath(workspace, "images/test.png"), join(workspace, "images", "test.png"))
  await assert.rejects(() => outputPath(workspace, "../outside/keep.png"), /relative/)
  await assert.rejects(() => outputPath(workspace, "link/keep.png"), /outside/)
  await assert.rejects(() => outputPath(workspace, "images/test.jpg"), /relative/)
  await writeFile(join(workspace, "images", "test.png"), "existing")
  await assert.rejects(() => outputPath(workspace, "images/test.png"), /already exists/)
  assert.equal(await readFile(join(outside, "keep.png"), "utf8"), "safe")
  await writeFile(join(workspace, "input.png"), "image")
  assert.equal(await inputPath(workspace, "input.png", [".png"]), join(workspace, "input.png"))
  await assert.rejects(() => inputPath(workspace, "../outside/keep.png", [".png"]), /supported relative/)
  await assert.rejects(() => inputPath(workspace, "link/keep.png", [".png"]), /outside/)
  await assert.rejects(() => inputPath(workspace, "input.png", [".wav"]), /supported relative/)
  assert.equal(await outputPath(workspace, "voice.wav", ".wav"), join(workspace, "voice.wav"))
})

// Narrow OpenChamber access to the image CLI; no model gets a general shell.
import { execFile } from "node:child_process"
import { lstat, mkdir } from "node:fs/promises"
import { dirname, isAbsolute, resolve } from "node:path"
import { promisify } from "node:util"
import { editAllowedWithinWorkspace } from "./workspace-files.js"
import { conflict, routes } from "./routing-guard.js"

const run = promisify(execFile)
const root = process.env.ATRIUM_ROOT

async function cli(args, timeout) {
  if (!root || !isAbsolute(root)) throw new Error("Atrium repository path is unavailable.")
  const python = resolve(root, ".venv-cluster/Scripts/python.exe")
  const script = resolve(root, "scripts/atrium.py")
  try {
    const result = await run(python, [script, ...args], {
      cwd: root, windowsHide: true, timeout, maxBuffer: 1024 * 1024,
    })
    return result.stdout.trim()
  } catch (error) {
    throw new Error(String(error.stderr || error.message).trim().slice(-500))
  }
}

export async function outputPath(workspace, value, extension = ".png") {
  if (typeof value !== "string" || !value.toLowerCase().endsWith(extension) || isAbsolute(value) ||
      value.split(/[\\/]/).some((part) => !part || part === "." || part === ".." || part.includes(":"))) {
    throw new Error(`Output must be a relative ${extension} path inside this workspace.`)
  }
  const path = resolve(workspace, value)
  if (!await editAllowedWithinWorkspace(workspace, path)) throw new Error("Output crosses outside the workspace.")
  await mkdir(dirname(path), { recursive: true })
  if (!await editAllowedWithinWorkspace(workspace, path)) throw new Error("Output crosses outside the workspace.")
  try {
    await lstat(path)
    throw new Error("Output already exists; choose a new filename.")
  } catch (error) {
    if (error.code !== "ENOENT") throw error
  }
  return path
}

export async function inputPath(workspace, value, extensions) {
  if (typeof value !== "string" || isAbsolute(value) ||
      value.split(/[\\/]/).some((part) => !part || part === "." || part === ".." || part.includes(":")) ||
      !extensions.some((extension) => value.toLowerCase().endsWith(extension))) {
    throw new Error("Input must be a supported relative file inside this workspace.")
  }
  const path = resolve(workspace, value)
  if (!await editAllowedWithinWorkspace(workspace, path)) throw new Error("Input crosses outside the workspace.")
  const info = await lstat(path)
  if (!info.isFile()) throw new Error("Input must be a regular file.")
  return path
}

async function sessionWorkspace(ctx, context) {
  const session = await ctx.session.get({ sessionID: context.sessionID })
  return session.location.directory
}

async function availableTask(ctx, context, task) {
  const snapshot = await routes()
  const alias = Object.entries(snapshot.aliases).find(([, row]) => row.default_for?.includes(task))?.[0]
  if (!alias) throw new Error(`No alias is configured for ${task}.`)
  await availableAlias(ctx, context, alias, snapshot)
  return alias
}

async function availableAlias(ctx, context, alias, snapshot = null) {
  snapshot ||= await routes()
  if (snapshot.aliases[alias]?.kind !== "image-generation" &&
      snapshot.aliases[alias]?.kind !== "vision" &&
      snapshot.aliases[alias]?.kind !== "speech-to-text" &&
      snapshot.aliases[alias]?.kind !== "text-to-speech") {
    throw new Error("Choose a media alias from models_inventory.")
  }
  const session = await ctx.session.get({ sessionID: context.sessionID })
  const reason = conflict(snapshot, session.model?.id, alias)
  if (reason) throw new Error(reason)
  return alias
}

export default {
  id: "atrium.media",
  async setup(ctx) {
    await ctx.tool.transform((editor) => {
      editor.namespace({ name: "models", description: "Discover and use local model aliases" })
      editor.add({
        name: "inventory",
        description: "List all live model aliases, their capabilities, descriptions, and readiness from the Atrium CLI.",
        input: { type: "object", properties: {}, additionalProperties: false },
        options: { namespace: "models", codemode: false },
        execute: async (_input, context) => {
          const snapshot = await routes()
          const session = await ctx.session.get({ sessionID: context.sessionID })
          const aliases = Object.entries(snapshot.aliases).map(([id, row]) => {
            const deployment = snapshot.deployments[row.deployment]
            return { id, description: row.description, kind: row.kind,
              deployment: row.deployment, node: deployment.node,
              resource_group: deployment.resource_group, ready: deployment.ready,
              unavailable_from_this_session: conflict(snapshot, session.model?.id, id) }
          })
          return { content: JSON.stringify({ current_alias: session.model?.id || null, aliases }) }
        },
      })
      editor.namespace({ name: "media", description: "Use local image, vision, and speech aliases" })
      editor.add({
        name: "inventory",
        description: "List image-generation aliases, their descriptions, and readiness from the Atrium CLI.",
        input: { type: "object", properties: {}, additionalProperties: false },
        options: { namespace: "media", codemode: false },
        execute: async (_input, context) => {
          const snapshot = await routes()
          const session = await ctx.session.get({ sessionID: context.sessionID })
          const aliases = Object.entries(snapshot.aliases).filter(([, row]) => row.kind === "image-generation")
          return { content: JSON.stringify(aliases.map(([id, row]) => ({ id, description: row.description,
            node: snapshot.deployments[row.deployment].node,
            ready: snapshot.deployments[row.deployment].ready,
            unavailable_from_this_session: conflict(snapshot, session.model?.id, id) }))) }
        },
      })
      editor.add({
        name: "generate",
        description: "Generate one image through the Atrium CLI. Quality is quick by default; request detailed for higher resolution, or supply an image alias from media_inventory for another profile such as goblin-sprite. Save only a new .png path inside this session's workspace.",
        input: {
          type: "object",
          properties: {
            prompt: { type: "string" },
            output: { type: "string", description: "New relative .png path inside this workspace" },
            quality: { type: "string", enum: ["quick", "detailed"] },
            alias: { type: "string", description: "Optional image alias from media_inventory" },
            size: { type: "string", description: "Optional width x height, up to 2048 x 2048" },
          },
          required: ["prompt", "output"], additionalProperties: false,
        },
        options: { namespace: "media", codemode: false },
        execute: async (input, context) => {
          if (typeof input.prompt !== "string" || !input.prompt.trim() || input.prompt.length > 4000) {
            throw new Error("Supply an image prompt of at most 4,000 characters.")
          }
          if (input.alias && input.quality) throw new Error("Choose either alias or quality, not both.")
          if (input.size && (!/^\d{2,4}x\d{2,4}$/.test(input.size) ||
              input.size.split("x").some((part) => Number(part) > 2048 || Number(part) < 16))) {
            throw new Error("Image size must be width x height, each from 16 to 2048.")
          }
          const quality = input.quality || "quick"
          if (input.alias) {
            const snapshot = await routes()
            if (snapshot.aliases[input.alias]?.kind !== "image-generation") throw new Error("Choose an image alias from media_inventory.")
            await availableAlias(ctx, context, input.alias, snapshot)
          } else {
            await availableTask(ctx, context, "image-" + quality)
          }
          const output = await outputPath(await sessionWorkspace(ctx, context), input.output)
          const args = input.alias ? ["image", input.alias, input.prompt, output] :
            ["image-" + quality, input.prompt, output, "--size", input.size || (quality === "detailed" ? "768x768" : "512x512")]
          if (input.alias && input.size) args.push("--size", input.size)
          await cli(args, 900_000)
          return { content: `Image saved to ${output}` }
        },
      })
      editor.add({
        name: "describe",
        description: "Describe an image in this session's workspace with the live image-understanding alias.",
        input: { type: "object", properties: { input: { type: "string" }, question: { type: "string" } },
          required: ["input"], additionalProperties: false },
        options: { namespace: "media", codemode: false },
        execute: async (input, context) => {
          await availableTask(ctx, context, "describe-image")
          const path = await inputPath(await sessionWorkspace(ctx, context), input.input, [".png", ".jpg", ".jpeg", ".webp"])
          if (input.question && (typeof input.question !== "string" || input.question.length > 4000)) throw new Error("Question is too long.")
          return { content: await cli(["describe-image", path, ...(input.question ? ["--question", input.question] : [])], 650_000) }
        },
      })
      editor.add({
        name: "read_text",
        description: "Read visible text from an image in this session's workspace.",
        input: { type: "object", properties: { input: { type: "string" } }, required: ["input"], additionalProperties: false },
        options: { namespace: "media", codemode: false },
        execute: async (input, context) => {
          await availableTask(ctx, context, "read-image")
          const path = await inputPath(await sessionWorkspace(ctx, context), input.input, [".png", ".jpg", ".jpeg", ".webp"])
          return { content: await cli(["read-image", path], 650_000) }
        },
      })
      editor.add({
        name: "speak",
        description: "Create a WAV speech file from text through the live speech-output alias.",
        input: { type: "object", properties: { text: { type: "string" }, output: { type: "string" } },
          required: ["text", "output"], additionalProperties: false },
        options: { namespace: "media", codemode: false },
        execute: async (input, context) => {
          if (typeof input.text !== "string" || !input.text.trim() || input.text.length > 4000) throw new Error("Supply at most 4,000 characters of speech text.")
          await availableTask(ctx, context, "speak")
          const path = await outputPath(await sessionWorkspace(ctx, context), input.output, ".wav")
          await cli(["speak", input.text, path], 300_000)
          return { content: `Speech saved to ${path}` }
        },
      })
      editor.add({
        name: "transcribe",
        description: "Transcribe a WAV, MP3, or M4A file in this session's workspace.",
        input: { type: "object", properties: { input: { type: "string" } }, required: ["input"], additionalProperties: false },
        options: { namespace: "media", codemode: false },
        execute: async (input, context) => {
          await availableTask(ctx, context, "transcribe")
          const path = await inputPath(await sessionWorkspace(ctx, context), input.input, [".wav", ".mp3", ".m4a"])
          return { content: await cli(["transcribe", path], 950_000) }
        },
      })
    })
  },
}

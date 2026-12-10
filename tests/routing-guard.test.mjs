import assert from "node:assert/strict"
import { test } from "node:test"
import { conflict } from "../config/openchamber/plugins/routing-guard.js"

const snapshot = {
  aliases: {
    reasoning: { deployment: "qwen" }, same: { deployment: "qwen" },
    vision: { deployment: "vision" }, quick: { deployment: "quick" },
    cpu: { deployment: "cpu" }, secondary: { deployment: "secondary" },
  },
  deployments: {
    qwen: { node: "primary", resource_group: "3090-gpu", exclusive_node: true },
    vision: { node: "primary", resource_group: "3090-gpu" },
    quick: { node: "secondary", resource_group: "2060-gpu" },
    cpu: { node: "primary", resource_group: "3090-cpu" },
    secondary: { node: "secondary", resource_group: "2060-gpu" },
  },
}

test("a session cannot call its own server or an incompatible placement", () => {
  assert.match(conflict(snapshot, "reasoning", "same"), /model server/)
  assert.match(conflict(snapshot, "reasoning", "vision"), /resource group/)
  assert.match(conflict(snapshot, "reasoning", "cpu"), /whole-machine/)
  assert.equal(conflict(snapshot, "reasoning", "quick"), null)
  assert.match(conflict(snapshot, "quick", "secondary"), /resource group/)
  assert.equal(conflict(snapshot, "quick", "cpu"), null)
})

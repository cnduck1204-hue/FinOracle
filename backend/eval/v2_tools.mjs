// Offline, independent ablations on identical serialized model inputs.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { modelToolResult } from '../dsh/bridge.mjs'

const require = createRequire(new URL('../dsh/bridge.mjs', import.meta.url))
const { estimateMessage, estimateToolsTokens } = require('@deepseek-ai/dsh-token-meter/estimate')
const { receipts, before, after } = JSON.parse(readFileSync(0, 'utf8'))

function measure(messages) {
  const texts = messages.map(x => JSON.stringify(x))
  return {
    messages: texts.length,
    bytes: texts.reduce((n, s) => n + Buffer.byteLength(s), 0),
    dsh_estimated_tokens: texts.reduce((n, text) => n + estimateMessage({ role: 'tool', content: [{ type: 'text', text }] }), 0),
  }
}

function contract({ prompt, tools }) {
  return {
    prompt_bytes: Buffer.byteLength(prompt),
    schema_bytes: Buffer.byteLength(JSON.stringify(tools)),
    dsh_estimated_tokens: estimateToolsTokens({ tools }) + estimateMessage({ role: 'system', content: [{ type: 'text', text: prompt }] }),
  }
}

const projected = receipts.map(([name, raw]) => modelToolResult(name, structuredClone(raw)))
const noWidgets = projected.map((value, i) => {
  const { source_for_all_evidence: shared, ...result } = value
  if (shared) result.evidence = result.evidence.map(row => ({ ...shared, ...row }))
  const [name, raw] = receipts[i]
  const expected = { ...raw }
  if (name === 'calculate_regulatory_ratio') {
    if (expected.widget?.note) expected.calculation_note = expected.widget.note
    delete expected.widget
    delete expected.widget_type
  }
  assert.deepEqual(result, expected)
  return result
})
console.log(JSON.stringify({
  receipts: {
    baseline: measure(receipts.map(([, raw]) => raw)),
    shared_ids_only: measure(receipts.map(([, raw]) => modelToolResult('get_article', raw))),
    no_ui_only: measure(noWidgets),
    combined: measure(projected),
  },
  contract: { before: contract(before), after: contract(after) },
  actual_model_calls: 0,
  actual_model_tokens: 0,
}))

import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { DraftMarkdown } from './ChatAnswer'
import { ChatPreview, createChatPreview, isPlainPreview, previewBlocks } from './ChatPreview'

const table =
  '**本条列明三项下限**\n\n| 指标 | 最低要求 |\n|---|---|\n| 核心一级资本充足率 | 5% |\n| 一级资本充足率 | 6% |\n| 资本充足率 | 8% |\n\n'
// Frozen study/observed.json answers.A.answer. A rendering sample, not a gold answer.
const historical =
  '《商业银行资本管理办法》（2023年发布，2024年1月1日起施行）第二十六条规定，商业银行各级资本充足率不得低于以下最低要求：核心一级资本充足率不得低于5%，一级资本充足率不得低于6%，资本充足率不得低于8% [1]。\n\n上述三项是最低要求；此外，该办法还规定了储备资本要求、逆周期资本要求以及系统重要性银行附加资本要求等，这些要求需在最低要求之上另行满足。'
const cases = {
  archived: historical,
  table: table + historical,
  long: Array(4)
    .fill(table + historical)
    .join('\n\n'),
}
const variants = ['full', 'blocks', 'plain'] as const

// Isolate parser work. Emulate memo's shallow equality explicitly since SSR has
// no retained DOM. This does not time mounting, layout, network or generation.
function measure(text: string, variant: (typeof variants)[number]) {
  const ms: number[] = []
  const html: string[] = []
  const cache: string[] = []
  let calls = 0
  let chars = 0
  let previous: string[] = []
  for (let end = 12; end < text.length + 12; end += 12) {
    const prefix = text.slice(0, end)
    const t = performance.now()
    const blocks = variant === 'full' ? [prefix] : previewBlocks(prefix)
    for (const [i, block] of blocks.entries()) {
      const caret = i === blocks.length - 1
      if (previous[i] === block && caret === (i === previous.length - 1)) continue
      if (variant === 'plain' && isPlainPreview(block)) {
        cache[i] = renderToStaticMarkup(
          <p>
            {block}
            {caret && <span className="chat-reply-caret" aria-hidden="true" />}
          </p>,
        )
      } else {
        calls++
        chars += block.length
        cache[i] = renderToStaticMarkup(<DraftMarkdown text={block} caret={caret} />)
      }
    }
    previous = blocks
    ms.push(performance.now() - t)
    html.push(cache.slice(0, blocks.length).join('').replace(/>\n+</g, '><'))
  }
  return { chars, calls, ms, html }
}

it('reduces Markdown work without changing any visible prefix in fixed replays', () => {
  const timed = process.env.FIN_STREAM_PERF === '1'
  for (const [name, text] of Object.entries(cases)) {
    const times: Record<string, number[]> = { full: [], blocks: [], plain: [] }
    for (let rep = 0; rep <= (timed ? 12 : 0); rep++) {
      const results = new Map<string, ReturnType<typeof measure>>()
      for (let i = 0; i < variants.length; i++) {
        const variant = variants[(i + rep) % variants.length]
        const sample = measure(text, variant)
        results.set(variant, sample)
        if (rep > 0) times[variant].push(...sample.ms)
      }
      const full = results.get('full')!
      if (rep === 0) {
        for (const [i, expected] of full.html.entries()) {
          const source = createChatPreview(text.slice(0, 12 * (i + 1)))
          expect(
            renderToStaticMarkup(<ChatPreview source={source} />).replace(/>\n+</g, '><'),
          ).toBe(expected)
        }
      }
      for (const variant of ['blocks', 'plain']) {
        const sample = results.get(variant)!
        expect(sample.html).toEqual(full.html)
        expect(sample.chars).toBeLessThan(full.chars)
      }
      if (rep === 12)
        for (const variant of variants) {
          const sorted = times[variant].sort((a, b) => a - b)
          const q = (n: number) => +sorted[Math.ceil(n * sorted.length) - 1].toFixed(4)
          const { calls, chars, ms } = results.get(variant)!
          console.log(
            JSON.stringify({
              name,
              variant,
              length: text.length,
              frames: ms.length,
              calls,
              chars,
              p50: q(0.5),
              p95: q(0.95),
            }),
          )
        }
    }
  }
}, 30_000)

// Render actual committed SSE data, not handcrafted expectations. No HTTP server.
import { json } from 'node:stream/consumers'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'

const root = resolve(import.meta.dirname, '../../frontend')
const require = createRequire(resolve(root, 'package.json'))
const { createServer } = await import(require.resolve('vite'))
const { createElement } = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const vite = await createServer({
  root,
  envDir: false,
  configFile: resolve(root, 'study/vite.config.ts'),
  server: { middlewareMode: true, watch: null, hmr: false },
  optimizeDeps: { noDiscovery: true },
  logLevel: 'error',
})
try {
  const { ChatAnswer } = await vite.ssrLoadModule('/src/components/ChatAnswer.tsx')
  const result = {}
  for (const [key, frames] of Object.entries(await json(process.stdin))) {
    const render = (outcome, live) => {
      if (!outcome) return null
      const html = renderToStaticMarkup(
        createElement(ChatAnswer, { live, completed: !live, outcome }),
      )
      const kinds = [...html.matchAll(/class="chat-widget chat-widget-([\w-]+)/g)].map((m) =>
        m[1] === 'calc' ? 'calculator' : m[1],
      )
      if (html.includes('chat-decision')) kinds.push('decision')
      if (kinds.length > 1) throw new Error(`${key}: multiple widgets ${kinds}`)
      // A closed native disclosure is an available interaction, not a second
      // visible set of values. Ignore its body for initial numeric recurrence.
      const textOf = (markup) => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ')
      const text = textOf(
        html.replace(
          /<details(?![^>]*\bopen\b)[^>]*>([\s\S]*?<\/summary>)[\s\S]*?<\/details>/g,
          '$1',
        ),
      )
      const factsOf = (text) =>
        (text.match(/\d+(?:\.\d+)?%|\d{4}-\d\d-\d\d|\d{4}年\d+月\s*\d{1,2}/g) || []).map((t) =>
          t.replace(
            /(\d{4})年(\d+)月\s*(\d+)/,
            (_, year, month, day) => `${year}-${month.padStart(2, '0')}-${day.padStart(2, '0')}`,
          ),
        )
      if (
        key === 'CALENDAR' &&
        !live &&
        !['中期报告', '年度报告'].every((label) => text.includes(label))
      )
        throw new Error('Missing a report label')
      if (
        key === 'CHECKLIST' &&
        !live &&
        ![
          '主要股东',
          '章程',
          '注册资本',
          '高级管理人员',
          '管理制度',
          '营业场所',
          '规定的其他条件',
        ].every((label) => text.includes(label))
      )
        throw new Error('Incomplete list')
      const facts = factsOf(text)
      return {
        widget: kinds[0] ?? null,
        facts,
        ...(text !== textOf(html) ? { allFacts: factsOf(textOf(html)) } : {}),
      }
    }
    const live = render(frames.live, true)
    const final = render(frames.done, false)
    if (live?.widget && live.widget !== final.widget) throw new Error(`${key}: unstable widget`)
    result[key] = { ...final, live_widget: live?.widget ?? null }
  }
  process.stdout.write(JSON.stringify(result))
} finally {
  await vite.close()
}

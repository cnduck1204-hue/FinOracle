// Run from frontend. No proxy, no provider, no app server. Real HTTP SSE, controlled
// at event boundaries: the browser must display the checkpoint BEFORE we send done.
import { createServer } from 'node:http'
import { readFile, mkdir, writeFile } from 'node:fs/promises'
import { resolve, join, extname } from 'node:path'
import { build } from 'vite'
import react from '@vitejs/plugin-react'
import { chromium, expect } from '@playwright/test'

const root = resolve(process.env.APP_ROOT || '.')
const side = process.env.SIDE || 'after'
const dest = resolve(process.env.OUTPUT || 'test-results/v2-browser')
const manual = process.argv.includes('--serve')
const fixture = JSON.parse(
  await readFile(new URL('../../docs/finoracle-study/perf-min.json', import.meta.url), 'utf8'),
)
const done = { ...fixture.done, as_of: '2026-12-21' }
const { checks, status, evidence_review, as_of } = done
const paragraph = { ...fixture.paragraph, checks, status, evidence_review, as_of }
const id = '98b46289-fb96-4bc9-b5e7-2ffd18d759de'
const user = {
  id,
  username: '研究员',
  email: 'test@example.com',
  role: 'user',
  status: 'active',
  created_at: '2026-10-28T00:00:00Z',
  updated_at: '2026-10-28T00:00:00Z',
}
const draftQuestion = '最低资本要求和储备资本要求是同一个概念吗？'
const draft = [
  '**最低资本要求**与储备资本要求需要分开核对。',
  '\n\n先查各级资本充足率的下限，再看储备资本适用条件。\n\n```ui:metric-cards\n{"items":[{"label":"待查要求","value":"两项"}]}\n```',
]
const quoteQuestion = '《商业银行资本管理办法》第二十六条原文'
const output = await build({
  root,
  configFile: false,
  envFile: false,
  plugins: [react()],
  define: { 'import.meta.env.VITE_API_BASE_URL': JSON.stringify('/api/v1') },
  logLevel: 'error',
  build: { write: false },
})
const assets = new Map(output.output.map((x) => ['/' + x.fileName, x.code ?? x.source]))
const mime = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.woff2': 'font/woff2',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
}
let stream,
  turn,
  errors = []
// Additional V2-only history cases: synthetic envelopes around a literal S05
// article and the same complete trial table as ChatAnswer.projection.test.tsx.
async function loadList() {
  const article = '第六十三条',
    title = '中华人民共和国证券投资基金法'
  const source = await readFile(
    new URL(`../../data/regulations/S05_${title}_2015年修正.md`, import.meta.url),
    'utf8',
  )
  const body = source
    .split(/(?=^第[一二三四五六七八九十百千零]+条 )/m)
    .find((line) => line.startsWith(article + ' '))
    .trim()
    .replace(/\n+/g, '\n> ')
  const citation = {
    ...done.citations[0],
    chunk_id: 1,
    article,
    document: { id: 'S05', title, issuer: null },
    version: {
      id: 'S05-test',
      version_note: '2015年修正',
      effective_date: '2015-04-24',
      validity_status: 'effective',
      source_url: null,
    },
  }
  turn.question = `《${title}》${article}原文`
  turn.result = {
    ...done,
    answer: `${turn.question}[1]\n\n> ${body}`,
    citations: [citation],
    verified: { kind: 'article', title: article, metrics: [] },
    checks: [{ ...done.checks[0], subject: article + '原文' }],
  }
}
function loadTrial() {
  const table = [
    '| 资本层级 | 试算充足率 | 最低线 | 含储备线 | 缺口（亿元） |',
    '| --- | --- | --- | --- | --- |',
    '| 核心一级 | 6% | 达到5% | 低于7.5% | 15 |',
    '| 一级 | 8% | 达到6% | 低于8.5% | 5 |',
    '| 总资本 | 10% | 达到8% | 低于10.5% | 5 |',
  ].join('\n')
  const spec = {
    kind: 'capital_adequacy',
    unit: '亿元',
    inputs: { cet1: 60, tier1: 80, total: 100, rwa: 1000 },
    buffer_pct: 2.5,
  }
  turn.question = '用题设数据试算资本充足率。'
  turn.result = {
    status: 'partial',
    citations: done.citations,
    answer: `**仅作示例。**[1]\n\n${table}\n\n按各级资本净额除以风险加权资产（1000亿元）试算。未确认机构档次。\n\n\`\`\`ui:calculator\n${JSON.stringify(spec)}\n\`\`\``,
  }
  return table
}
async function verifyHistoryWidgets(page, answer, sample) {
  const overflow = () =>
    page.evaluate(() =>
      Math.max(
        document.documentElement.scrollWidth - innerWidth,
        ...Array.from(
          document.querySelectorAll('.chat-answer-body'),
          (x) => x.scrollWidth - x.clientWidth,
        ),
      ),
    )
  await loadList()
  await page.reload()
  const boxes = answer.getByRole('checkbox')
  await expect(boxes).toHaveCount(5)
  await boxes.first().check()
  await expect(boxes.first()).toBeChecked()
  await expect(answer).toContainText('勾选仅记录阅读进度，不代表符合条件')
  const copy = page.getByRole('button', { name: '复制回答' })
  await copy.click()
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toContain(turn.result.answer)
  sample.listOverflow = await overflow()
  expect(sample.listOverflow).toBe(0)
  const table = loadTrial()
  await page.reload()
  const trial = answer.locator('.chat-trial-details')
  await expect(trial).toBeVisible()
  await expect(trial).not.toHaveAttribute('open', '')
  await trial.locator('summary').click()
  await trial.getByLabel('核心一级资本净额').fill('67')
  await expect(trial.locator('.chat-calc-row-top strong').first()).toHaveText(/^6\.70*%$/)
  sample.trialOverflow = await overflow()
  expect(sample.trialOverflow).toBe(0)
  await copy.click()
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText())
  await expect.poll(clipboard).toContain('核心一级资本净额 60')
  expect(await clipboard()).not.toContain('核心一级资本净额 67')
  expect(await clipboard()).toContain(table)
  sample.checklistAndTrial = true
}
const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost').pathname
  const json = (obj) => {
    res.setHeader('Content-Type', 'application/json')
    res.end(JSON.stringify(obj))
  }
  if (url === '/advance' && manual) {
    if (req.method === 'POST') {
      stream?.finish()
      if (turn) {
        if (req.url === '/advance?list') await loadList()
        if (req.url === '/advance?trial') loadTrial()
      }
    }
    res.setHeader('Content-Type', 'text/html; charset=utf-8')
    return res.end(
      '<form method="post"><button formaction="/advance">交付终态</button><button formaction="/advance?list">替换历史为条件清单</button><button formaction="/advance?trial">替换历史为试算</button></form>请先发送问题。替换历史后刷新工作台。',
    )
  }
  if (!url.startsWith('/api/')) {
    const key = assets.has(url) ? url : '/index.html'
    res.setHeader('Content-Type', mime[extname(key)] || 'application/octet-stream')
    return res.end(assets.get(key))
  }
  const path = url.slice('/api/v1'.length)
  if (path === '/ready') return json({ status: 'ok' })
  if (path === '/users/me') return json(user)
  if (['/auth/login', '/auth/refresh'].includes(path))
    return json({
      user,
      access_token: 'fixture',
      refresh_token: 'fixture-refresh',
      token_type: 'bearer',
      expires_in: 1800,
    })
  if (path === '/library/facets')
    return json({ categories: [], tags: [], total_documents: 0, total_chunks: 0 })
  if (path === '/library') return json({ items: [], page: 1, page_size: 20, total: 0 })
  if (path === '/favorites/lookup') return json({ items: {} })
  if (path === '/chat/sessions')
    return json(req.method === 'POST' ? { id } : { items: [], next_cursor: null })
  if (path === `/chat/sessions/${id}`)
    return json({
      id,
      title: turn?.question,
      turns: turn ? [turn] : [],
      through_seq: 2,
      next_before_seq: null,
    })
  if (path === '/chat/references/chunk/127')
    return json({
      ...done.citations[0],
      content: done.answer.split('\n\n')[1].replace(/^> /gm, ''),
    })
  if (path !== '/chat/stream') {
    errors.push(path)
    res.statusCode = 404
    return json({})
  }
  let body = ''
  for await (const chunk of req) body += chunk
  const { question } = JSON.parse(body)
  const quote = question.includes('第二十六条')
  const delivery = req.headers['x-answer-delivery'] ?? 'absent'
  const v2 = delivery === 'preview-v2'
  turn = { question, id: done.turn_id, state: 'running', result: null }
  res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' })
  let seq = 0
  const push = (event, data) =>
    res.write(`id: ${++seq}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
  const delta = (i) => {
    if (delivery !== 'checkpointed') push('answer_delta', { text: draft[i] })
  }
  push('turn', { session_id: id, turn_id: turn.id })
  if (quote) {
    push('tool', {
      id: 'lookup',
      tool: 'get_article',
      target: '商业银行资本管理办法 · 第二十六条',
      state: 'completed',
      summary: '返回 1 段条文',
    })
    push('paragraph', v2 ? paragraph : fixture.paragraph)
  } else {
    push('model', { attempt: 1, state: 'running' })
    push('progress', { stage: 'generating' })
    delta(0)
  }
  stream = {
    delivery,
    more: () => delta(1),
    disconnect: () => {
      turn.state = 'interrupted'
      turn.result = {
        status: 'partial',
        answer: done.answer,
        citations: done.citations,
        verified: done.verified,
      }
      res.end()
    },
    finish: () => {
      if (res.writableEnded || res.destroyed) return
      turn.state = 'completed'
      turn.result = quote
        ? done
        : {
            status: 'insufficient_evidence',
            answer: '现有依据不足以完成对比。',
            citations: [],
            turn_id: turn.id,
          }
      if (!quote) push('paragraph', { text: turn.result.answer, citations: [] })
      push('done', turn.result)
      res.end()
    },
  }
  const current = stream
  res.on('close', () => {
    current.closed = true
  })
})
await new Promise((ok) => server.listen(0, '127.0.0.1', ok))
const origin = `http://127.0.0.1:${server.address().port}`
if (manual)
  console.log(
    `${origin}/login — 问题含“第二十六条”时直接出核验段，其他问题出预览。另一标签页打开 ${origin}/advance 点击交付终态。`,
  )
else {
  const browser = await chromium.launch()
  const report = { side, chromium: browser.version(), samples: [] }
  try {
    await mkdir(dest, { recursive: true })
    for (const [width, height] of [
      [1440, 900],
      [390, 844],
    ]) {
      for (const scenario of ['preview', 'card', 'disconnect']) {
        turn = stream = undefined
        const sample = { width, height, scenario }
        report.samples.push(sample)
        const page = await browser.newPage({
          viewport: { width, height },
          locale: 'zh-CN',
          colorScheme: 'light',
          permissions: ['clipboard-read', 'clipboard-write'],
          serviceWorkers: 'block',
        })
        page.setDefaultTimeout(6000)
        page.on('pageerror', (e) => {
          errors.push(e.message)
          console.error(e)
        })
        await page.route('**/*', (route) => {
          if (new URL(route.request().url()).origin === origin) return route.continue()
          errors.push('nonlocal')
          return route.abort()
        })
        await page.goto(origin + '/login')
        await page.getByLabel('用户名或邮箱', { exact: true }).fill('test_user')
        await page.getByLabel('密码', { exact: true }).fill('Password123')
        const ready = page.waitForResponse((r) => r.url().includes('/chat/sessions?'))
        await page.getByRole('button', { name: '进入工作台', exact: true }).click()
        await ready
        await page.waitForURL('**/chat')
        const input = page.getByLabel('你想了解什么？')
        await input.fill(scenario === 'preview' ? draftQuestion : quoteQuestion)
        await page.getByRole('button', { name: '发送问题' }).click()
        const stop = page.getByRole('button', { name: '停止生成' })
        const answer = page.locator('.chat-answer-body')
        const cards = answer.locator('.chat-metric-card')
        await expect(stop).toBeVisible()
        await expect.poll(() => stream?.delivery).toBe(side === 'before' ? 'absent' : 'preview-v2')
        sample.delivery = stream.delivery
        const capture = async () => {
          await page.evaluate(() => document.fonts.ready)
          const overflow = await page.evaluate(() =>
            Math.max(
              document.documentElement.scrollWidth - innerWidth,
              ...Array.from(
                document.querySelectorAll('.chat-answer-body'),
                (x) => x.scrollWidth - x.clientWidth,
              ),
            ),
          )
          sample.overflow = overflow
          expect(overflow).toBe(0)
          await page.screenshot({
            path: join(dest, `${side}-${scenario}-${width}.png`),
            animations: 'disabled',
          })
        }
        if (scenario === 'preview') {
          await expect(page.getByText('第 1 次模型调用', { exact: false }).first()).toBeAttached()
          await expect(answer).toContainText('分开核对')
          stream.more()
          await expect(answer).toContainText('适用条件')
          await expect(page.getByText(/尚未核验/).first()).toBeVisible()

          sample.previewVisible = (await page.getByText(/适用条件/).count()) > 0
          await expect(cards).toHaveCount(side === 'before' ? 1 : 0)
          sample.draftCards = await cards.count()
          await expect(answer).not.toContainText('ui:metric-cards')
          if (side === 'after') await expect(answer).not.toContainText('待查要求')
          await expect(page.getByRole('button', { name: '复制回答' })).toHaveCount(0)
          await capture()
          await stop.click()
          await expect(stop).toHaveCount(0)
          await expect.poll(() => stream.closed).toBe(true)
          await expect(page.getByText(/分开核对/)).toHaveCount(0)
          sample.cancelled = true
        } else {
          await expect(answer).toContainText('核心一级资本充足率')
          await expect(cards).toHaveCount(side === 'before' ? 0 : 3)
          await expect(page.getByRole('button', { name: '复制回答' })).toHaveCount(0)
          sample.checkpointCards = await cards.count()
          if (side === 'after') {
            await expect(page.getByText('本段来源已核对')).toBeVisible()
            await expect(page.getByText(/尚未核验/)).toHaveCount(0)
            for (const card of await cards.all()) await expect(card).toBeInViewport({ ratio: 0.95 })
          }
          if (scenario === 'disconnect') {
            stream.disconnect()
            await expect(page.getByText('本轮回答未完成。')).toBeVisible()
            await expect(answer).toContainText('不得低于5%')
            await expect(cards).toHaveCount(0)
            await expect(page.getByText('本段来源已核对')).toHaveCount(0)
            if (side === 'after') await expect(page.getByText(/来源已核对/)).toHaveCount(0)
            await page.reload()
            await expect(answer).toContainText('不得低于5%')
            await expect(cards).toHaveCount(0)
            await expect(page.getByText('本段来源已核对')).toHaveCount(0)
            if (side === 'after') await expect(page.getByText(/来源已核对/)).toHaveCount(0)
            sample.partialRecovered = true
          } else {
            await capture()
            sample.liveHeight = (await answer.boundingBox()).height
            stream.finish()
            await expect(stop).toHaveCount(0)
            await expect(cards).toHaveCount(3)
            sample.doneHeight = (await answer.boundingBox()).height
            if (side === 'after')
              expect(Math.abs(sample.doneHeight - sample.liveHeight)).toBeLessThan(1)
            const rendered = await answer.innerText()
            for (const rate of ['5%', '6%', '8%']) expect(rendered.split(rate)).toHaveLength(2)
            await expect(page.getByText(/可信度|匹配度/)).toHaveCount(0)
            await page.getByRole('button', { name: '查看完整原文' }).click()
            await expect(answer).toContainText('不得低于5%')
            await page.getByRole('button', { name: '按指标查看' }).click()
            await expect(cards).toHaveCount(3)
            await page.getByRole('button', { name: '复制回答' }).click()
            const clipboard = () => page.evaluate(() => navigator.clipboard.readText())
            await expect
              .poll(async () => (await clipboard()).slice(0, done.answer.length))
              .toBe(done.answer)
            const copied = await clipboard()
            if (side === 'before') expect(copied).toBe(done.answer)
            else {
              expect(copied).toContain(done.as_of)
              expect(copied).toContain(done.citations[0].version.version_note)
            }
            const download = page.waitForEvent('download')
            await page.getByRole('button', { name: '导出 Markdown' }).click()
            expect(await readFile(await (await download).path(), 'utf8')).toContain(copied)
            await answer.locator('[data-citation-number="1"]').click()
            await expect(page.locator('.chat-source blockquote')).toContainText('不得低于8%')
            await page.reload()
            await expect(cards).toHaveCount(3)
            expect(await answer.innerText()).toBe(rendered)
            sample.originalCopyExportCitationHistory = true
            if (side === 'after') await verifyHistoryWidgets(page, answer, sample)
          }
        }
        await page.close()
        console.log(sample)
      }
    }
    expect(errors).toEqual([])
    await writeFile(join(dest, `${side}.json`), JSON.stringify(report, null, 2) + '\n')
  } catch (e) {
    console.error(errors)
    console.error(
      (await browser.contexts().at(-1)?.pages()[0]?.locator('body').innerText())?.slice(-900),
    )
    throw e
  } finally {
    await browser.close()
    server.close()
    server.closeAllConnections()
  }
}

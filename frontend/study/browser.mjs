// Optional local test. Start only this study's static preview first, never the app.
// Uses a new browser context; checks no /api calls or other origins are requested.
import { chromium, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'

const origin = 'http://127.0.0.1:4197'
const browser = await chromium.launch()
const report = { browser: browser.version(), requests: [], errors: [], samples: [], checks: [] }
try {
  for (const [width, height] of [
    [1366, 900],
    [375, 812],
  ]) {
    const context = await browser.newContext({
      viewport: { width, height },
      reducedMotion: 'reduce',
      serviceWorkers: 'block',
    })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    page.on('pageerror', (e) => report.errors.push(e.message))
    page.on('request', (r) => {
      const url = new URL(r.url())
      if (url.origin !== origin || url.pathname.startsWith('/api/'))
        report.requests.push(url.pathname)
    })
    const load = async (query) => {
      await page.goto(`${origin}/?${query}`)
      await expect(page.locator('main.study')).toHaveCount(1)
      await page.evaluate(() => document.fonts.ready)
    }
    const click = (name) => page.getByRole('button', { name, exact: true }).click()
    const quote = page.locator('.chat-source blockquote')
    for (const mode of 'ABCDDCBAABCDDCBA') {
      await load(`mode=${mode}`)
      const bounds = await page.evaluate(() => {
        const body = document.querySelector('.chat-answer-body')
        const nodes = Array.from(body.querySelectorAll('tbody tr,.chat-metric-card'))
        return {
          overflow: document.documentElement.scrollWidth - innerWidth,
          innerOverflow: body.scrollWidth - body.clientWidth,
          rows: nodes.map((n) => ({
            text: n.innerText,
            y: n.getBoundingClientRect().y,
            bottom: n.getBoundingClientRect().bottom,
          })),
        }
      })
      expect(bounds.rows).toHaveLength(3)
      expect(bounds.overflow).toBe(0)
      await click('回放计时')
      const out = page.locator('output')
      await expect(out).toContainText('useful')
      const timing = JSON.parse(
        (await out.innerText())
          .split('{')
          .slice(1)
          .map((x) => '{' + x)
          .join(''),
      )
      report.samples.push({ width, height, mode, ...bounds, ...timing })
    }
    await click('查看引用 1')
    await expect(quote).toContainText('核心一级资本充足率不得低于5%')
    await click('关闭引用')
    await expect(quote).toHaveCount(0)
    await load('mode=D')
    await click('改看文字')
    await expect(page.locator('.chat-answer-body li')).toHaveCount(3)
    await click('按指标查看')
    await expect(page.locator('.chat-metric-card')).toHaveCount(3)
    await click('查看引用 1')
    await expect(quote).toContainText('资本充足率不得低于8%')
    await click('关闭引用')
    await expect(page.getByRole('button', { name: '查看引用 1' })).toBeFocused()
    const [dl] = await Promise.all([page.waitForEvent('download'), click('导出 Markdown')])
    const exportText = await readFile(await dl.path(), 'utf8')
    for (const token of ['5%', '6%', '8%', '第二十六条', '2023年发布', '[1]', '不能据此'])
      expect(exportText).toContain(token)
    expect(exportText).not.toContain('ui:')
    await dl.delete()
    for (const fault of ['broken', 'missing', 'swapped', 'stale', 'interrupt', 'no-intent']) {
      await load(`mode=D&fault=${fault}`)
      await expect(page.locator('.chat-answer-body li')).toHaveCount(3)
      await expect(page.locator('.chat-metric-card')).toHaveCount(0)
      if (fault !== 'no-intent') await expect(page.locator('.study-notice')).toBeVisible()
    }
    await load('case=OBS&mode=A')
    await page.locator('.confidence-pill').click()
    await expect(page.locator('.confidence-panel')).toContainText('部分正文未标注制度引用')
    await load('case=ULT-QA-18')
    await page.getByLabel('核心一级资本净额', { exact: true }).fill('40')
    await expect(page.locator('.chat-calc-conclusion')).toContainText('未满足基础最低资本要求')
    await page.reload()
    await expect(page.getByLabel('核心一级资本净额', { exact: true })).toHaveValue('60')
    await load('case=FOLLOW')
    await page.locator('summary').click()
    await expect(page.locator('.chat-answer-body')).toHaveCount(2)
    await page.locator('.chat-turn-assistant [data-citation-number="2"]').click()
    await expect(quote).toContainText('杠杆率不得低于4%')
    report.checks.push({ width, passed: true })
    await context.close()
  }
  expect(report.requests).toEqual([])
  expect(report.errors).toEqual([])
} finally {
  await browser.close()
  console.log(JSON.stringify(report, null, 2))
}

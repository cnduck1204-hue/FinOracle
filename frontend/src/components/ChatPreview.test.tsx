import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatAnswer, ChatToolPreviewCard } from './ChatAnswer'
import { ChatPreview, createChatPreview, isPlainPreview, previewBlocks } from './ChatPreview'

function render(text: string) {
  return renderToStaticMarkup(
    <ChatAnswer
      outcome={{ answer: '', citations: [] }}
      live
      completed={false}
      previewBody={<ChatPreview source={createChatPreview(text)} />}
    />,
  )
}

afterEach(() => vi.unstubAllGlobals())

it('exposes every incoming delta immediately but requests only one redraw per screen frame', () => {
  const redraw = vi.fn()
  let flush!: () => void
  const schedule = vi.fn((callback: () => void) => {
    flush = callback
    return 1
  })
  const cancel = vi.fn()
  vi.stubGlobal('requestAnimationFrame', schedule)
  vi.stubGlobal('cancelAnimationFrame', cancel)
  const draft = createChatPreview('核心')
  draft.append('一级')
  expect(draft.read()).toBe('核心一级')
  const unsubscribe = draft.subscribe(redraw)
  for (const delta of ['资本', '充足率', '不得', '低于', '5%']) draft.append(delta)
  expect(draft.read()).toBe('核心一级资本充足率不得低于5%')
  expect(schedule).toHaveBeenCalledOnce()
  flush()
  expect(redraw).toHaveBeenCalledOnce()
  draft.append('。')
  expect(schedule).toHaveBeenCalledTimes(2)
  unsubscribe()
  expect(cancel).toHaveBeenCalledOnce()
  flush()
  expect(redraw).toHaveBeenCalledOnce()
  // Remounting a live conversation reads the latest prefix, not the last paint.
  draft.append('另有附加条件。')
  expect(draft.read()).toContain('5%。另有附加条件。')
  expect(createChatPreview('不同轮次').read()).toBe('不同轮次')
})

it('marks ordinary text as pending while preserving incremental Markdown and one caret', () => {
  expect(isPlainPreview('制度原文：不得低于5.5%。')).toBe(true)
  for (const text of ['待核对[1]', '资料缺口：缺少例外', '1. 甲', '**不适用**', '公式 $x$'])
    expect(isPlainPreview(text)).toBe(false)
  const text = '第一段。\n\n**注意例外**\n\n| 项目 | 下限 |\n| --- | --- |\n| 甲 | 5% |\n\n正在核对'
  expect(previewBlocks(text)).toHaveLength(4)
  const html = render(text)
  expect(html).toContain('生成中，尚未核验')
  expect(html).toContain('<strong>注意例外</strong>')
  expect(html).toContain('<table>')
  expect(html).toContain('正在核对')
  expect(html.match(/chat-reply-caret/g)).toHaveLength(1)
  expect(html).not.toContain('复制回答')
})

it('keeps ambiguous Markdown constructs in one parser context', () => {
  for (const md of [
    '- 一\n\n- 二',
    '```text\n甲\n\n乙\n```',
    '$$\na\n\nb\n$$',
    '> 引文\n\n> 续文',
    '[甲][b]\n\n[b]: /path',
  ]) {
    expect(previewBlocks(md)).toEqual([md])
  }
})

it('does not parse a draft widget or invent verification, even across blank lines and truncation', () => {
  for (const fence of ['```', '~~~']) {
    const card = fence + 'ui:metric-cards\n{\n\n"items":[{"label":"混入的数字","value":"9%"}]}\n'
    for (const end of ['', fence, fence + '\n\n例外待核。']) {
      const html = render('仍在查证[1]。\n\n' + card + end)
      expect(html).toContain('仍在查证')
      if (end.endsWith('。')) expect(html).toContain('例外待核。')
      expect(html).not.toMatch(
        /9%|混入的数字|chat-widget|chat-metric-card|ui:metric|查看引用|来源已核对/,
      )
      expect(html).toContain('chat-card-skeleton')
      expect(html).toContain('正在核对并生成指标视图…')
    }
  }
})

it('renders completed items of Tier 2 structural cards progressively as unverified drafts', () => {
  const html = render(
    '前文。\n\n```ui:timeline\n{"title":"沿革","events":[{"date":"2024","title":"发布","status":"past"},{"date":"2025","title":"未完',
  )
  expect(html).toContain('chat-card-draft')
  expect(html).toContain('草稿预览 · 尚未核验')
  expect(html).toContain('2024')
  expect(html).toContain('发布')
  expect(html).not.toContain('未完')
  expect(html).not.toContain('来源已核对')

  // No complete items yet -> falls back to skeleton placeholder.
  const empty = render('```ui:timeline\n{"events":[{"date":"2024"')
  expect(empty).toContain('chat-card-skeleton')
  expect(empty).not.toContain('chat-card-draft')

  // Charts stay as skeleton while incomplete, then render complete once closed
  // so trailing prose appears below an already-rendered chart instead of a skeleton.
  const partialChart = render(
    '前文。\n\n```ui:chart\n{"labels":["Q1","Q2"],"series":[{"name":"充足率","values":[61',
  )
  expect(partialChart).toContain('chat-card-skeleton')
  expect(partialChart).toContain('正在汇总数据并绘制图表…')
  expect(partialChart).not.toContain('chat-card-draft')

  const completeChart = render(
    '前文。\n\n```ui:chart\n{"unit":"%","labels":["Q1","Q2"],"series":[{"name":"充足率","values":[61,55]}]}\n```\n\n后续分析。',
  )
  expect(completeChart).toContain('chat-card-draft')
  expect(completeChart).not.toContain('chat-card-skeleton')
  expect(completeChart.indexOf('data-draft-card="chart"')).toBeLessThan(
    completeChart.indexOf('后续分析。'),
  )

  const previewHtml = renderToStaticMarkup(
    <ChatToolPreviewCard
      kind="ui:calculator"
      spec={{
        kind: 'overdue_classification',
        unit: '天',
        buffer_pct: 0,
        inputs: { days: 95, technical: 0 },
      }}
    />,
  )
  expect(previewHtml).toContain('工具结果预览 · 正文生成中')
  expect(previewHtml).toContain('次级类')
})

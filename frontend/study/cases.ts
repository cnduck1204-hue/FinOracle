import { isChatVerifiedSummary } from '../src/lib/chat-stream'
import fixed from './fixed.json'
import observed from './observed.json'
import type { ChatCitation, ChatReference, ChatAnswerContent } from '../src/lib/types'

export const modes = ['A', 'B', 'C', 'D'] as const
export type Mode = (typeof modes)[number]
type Source = keyof typeof fixed.sources
const questions = {
  MIN: '《商业银行资本管理办法》第二十六条的最低资本要求是多少？',
  LEV: '《商业银行资本管理办法》第三十条对杠杆率有何要求？',
  SOL: '《保险公司偿付能力管理规定》第八条的达标条件有哪些？',
  GAP: '《商业银行资本管理办法》第二十六条的最低资本要求是多少？仅依据本条，未达到的罚款金额是多少？',
  FOLLOW:
    '那非系统重要性第二档银行的杠杆率和一级资本充足率都写了5.8%，只比各自最低线，哪一项要补，差多少个百分点？',
  OBS: observed.question,
  ...fixed.questions,
}
export type Case = keyof typeof questions
export const cases = Object.keys(questions) as Case[]
export const examples: Record<Case, [Source[], string]> = {
  OBS: [[], ''],
  FOLLOW: [[], ''],
  GAP: [
    ['B02-26'],
    '仅按本条，核心一级资本充足率不得低于5%，一级资本充足率不得低于6%，资本充足率不得低于8%。[1] **不能据此确定罚款金额**，需补充适用的处罚依据和具体情形。',
  ],
  MIN: [['B02-26'], ''],
  'FO-EX-02': [['B02-26'], ''],
  LEV: [['B02-30'], '商业银行杠杆率不得低于 **4%**；系统重要性银行还应满足附加杠杆率要求。[1]'],
  SOL: [
    ['I02'],
    '保险公司须**同时**满足：核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、风险综合评级在B类及以上。任一项不符合即不达标。[1]',
  ],
  H01: [
    ['B02-5', 'B02-30'],
    '**缺0.6亿元**。按题设非系统重要性第二档银行、分母不变：杠杆率约为35.8÷910＝3.9341%[1]，低于4%的最低线；需一级资本净额36.4亿元。[2]',
  ],
  H04: [
    ['B02-26', 'B02-30'],
    '只比各自最低线，非系统重要性第二档银行的**一级资本充足率需补0.2个百分点**（5.8%对6%）[1]；杠杆率高出最低线1.8个百分点（5.8%对4%）。[2]',
  ],
  H08: [
    ['S05'],
    '仅按第八十七条，**不重召本身不违反强制义务**。首次48%未达二分之一。召集人可以、并非必须在原公告的大会召开时间三个月以后、六个月以内就原定事项重召；须有代表三分之一以上基金份额的持有人参加方可召开。[1]',
  ],
  H09: [
    ['B02-6', 'B02-5', 'B02-30'],
    '**不能直接认定第三档**。94亿元低于100亿元，但境外债务空白不等于零，需确认境外债权债务合计为零，另看监管调整。[1] 若另确认适用第三十条，非系统重要性银行按题设3.76÷94＝4%[2]，恰好达到最低线。[3]',
  ],
  H10: [
    ['B04-12', 'B04-13'],
    '**至少可疑**：360天超过270天，已减值且89.8%达到50%以上。[1] 仅按给定事实，尚未强制归为损失类：恰好360天不是超过360天，未进入破产清算，89.8%也未达到90%。[2]',
  ],
  H11: [
    ['G05'],
    '**贷款例外不延及担保**。国务院决定可以向该特定非银行金融机构提供贷款，但中国人民银行不得向任何单位和个人提供担保。[1]',
  ],
  'ULT-QA-15': [
    ['B03', 'B02-end'],
    '**试行办法不能再作为现行依据。** 该办法自2013年1月1日起施行[1]，2020年适用；新版自2024年1月1日起施行，同时废止试行办法。[2]',
  ],
  'ULT-QA-18': [
    ['B02-5', 'B02-26', 'B02-27'],
    '按题设一般口径，**满足三项最低要求，但不满足储备资本要求**。60、80、100亿元分别除以1000亿元，核心一级、一级、总资本充足率依次为6%、8%、10%[1]，均达到5%、6%、8%最低线[2]；按2.5%储备计算，分别低于7.5%、8.5%、10.5%[3]。须另核机构档次、监管调整与附加要求；各层缺口不可相加。下方试算不改写原答。',
  ],
}
const metadata: Record<string, [string, string, string | null]> = {
  B02: ['商业银行资本管理办法', '2023年发布', '2024-01-01'],
  B03: ['商业银行资本管理办法（试行）', '2012年', '2013-01-01'],
  I02: ['保险公司偿付能力管理规定', '2021年发布', '2021-03-01'],
  S05: ['中华人民共和国证券投资基金法', '2015年修正', null],
  G05: ['中华人民共和国中国人民银行法', '2003年修正', null],
  B04: ['商业银行金融资产风险分类办法', '2023年发布', '2023-07-01'],
}
export function reference(key: Source): ChatReference {
  const { content, start, end } = fixed.sources[key]
  const id = key.split('-')[0]
  const [title, version_note, effective_date] = metadata[id]
  return {
    chunk_id: Object.keys(fixed.sources).indexOf(key) + 1,
    document: { id, title, issuer: null },
    version: {
      id: `${id}@${version_note}`,
      version_note,
      document_number: null,
      published_date: null,
      effective_date,
      expiry_date: id === 'B03' ? '2024-01-01' : null,
      validity_status: id === 'B03' ? 'repealed' : effective_date ? 'effective' : 'unknown',
      source_url: null,
    },
    article: content.match(/^第.+?条/)?.[0] ?? (id === 'B03' ? '公布说明' : '附则施行段'),
    chapter: '',
    section: '',
    heading: '',
    page_start: id === 'G05' ? start : null,
    page_end: id === 'G05' ? end : null,
    content,
  }
}
function cite(key: Source, i: number): ChatCitation {
  const { content: _, ...ref } = reference(key)
  return { ...ref, kind: 'chunk', number: i + 1 }
}
export const client = {
  async getChatReference(id: number) {
    if (id === observed.source.chunk_id) return observed.source
    const key = (Object.keys(fixed.sources) as Source[])[id - 1]
    if (!key) throw Error('没有此快照')
    return reference(key)
  },
  async lookupFavorites() {
    return { items: {} }
  },
}

export const items = [
  { label: '核心一级资本充足率', value: '≥ 5%' },
  { label: '一级资本充足率', value: '≥ 6%' },
  { label: '资本充足率', value: '≥ 8%' },
]
const published = reference('B02-26')
const scope = '仅列第二十六条的最低要求，不能据此认定个别银行全面达标。'
const source = '《商业银行资本管理办法》（2023年发布）第二十六条[1]'
const intro = `商业银行各级资本充足率最低要求，见${source}。`
export const approved = `${intro}\n\n${items.map((x) => `- ${x.label}不得低于${x.value.slice(2)}`).join('\n')}\n\n${scope}`
const table = `${intro}\n\n|层级|最低要求|\n|---|---|\n${items.map((x) => `|${x.label}|不得低于${x.value.slice(2)}|`).join('\n')}\n\n${scope}`
const fence = (name: string, json: string) => '```ui:' + name + '\n' + json + '\n```'
const metricJSON = JSON.stringify({ items })
const fenced = `${intro}\n\n${fence('metric-cards', metricJSON)}\n\n${scope}`
// Closed fixture, not a recognizer for arbitrary prose. Only the frozen canonical
// bytes and a unique matching citation can be projected; no loose JSON salvage.
export function validProjection(
  text: string,
  refs: ChatCitation[],
  detail: ChatReference,
  payload: string,
) {
  const ref = refs[0]
  return (
    refs.length === 1 &&
    ref.kind === 'chunk' &&
    ref.number === 1 &&
    ref.chunk_id === published.chunk_id &&
    ref.document.id === published.document.id &&
    ref.document.title === published.document.title &&
    ref.article === published.article &&
    JSON.stringify(ref.version) === JSON.stringify(published.version) &&
    JSON.stringify(detail) === JSON.stringify(published) &&
    text === approved &&
    payload === metricJSON &&
    published.content ===
      [
        '第二十六条 商业银行各级资本充足率不得低于如下最低要求：',
        ...items.map((x, i) => `（${'一二三'[i]}）${x.label}不得低于${x.value.slice(2)}。`),
      ].join('\n\n')
  )
}
export const failures = [
  'ok',
  'broken',
  'missing',
  'swapped',
  'stale',
  'interrupt',
  'no-intent',
] as const
export type Failure = (typeof failures)[number]
export function plan(id: Case, mode: Mode, failure: Failure = 'ok', plain = false) {
  if (id === 'OBS') {
    const final = observed.answers[mode] as ChatAnswerContent
    return {
      question: observed.question,
      metric: false,
      calc: false,
      notice: '实测样本 · 仅提供第二十六条，条外主张未获本轮依据支持。',
      final,
      paragraph: final,
      draft: final.answer,
    }
  }
  const [keys, baseline] = examples[id === 'FOLLOW' ? 'H04' : id]
  const refs = keys.map(cite)
  const metric = id === 'MIN' || id === 'FO-EX-02'
  const intent = metric && failure !== 'no-intent' ? '[metrics]' : ''
  const fixture = metric ? approved : baseline
  const calc = id === 'ULT-QA-18'
  let answer = fixture,
    notice = ''
  if (metric) {
    if (mode === 'A') answer = table
    else if (mode === 'B') answer = fenced
    else if (!plain && (mode === 'C' || intent === '[metrics]')) {
      const payload =
        failure === 'broken'
          ? metricJSON.slice(0, -2)
          : failure === 'missing'
            ? JSON.stringify({ items: items.slice(1) })
            : failure === 'swapped'
              ? metricJSON.replace('5%', '6%')
              : metricJSON
      const detail =
        failure === 'stale'
          ? { ...published, version: { ...published.version, id: 'other' } }
          : published
      if (failure === 'interrupt') notice = '交付中断，仅保留已送达的文字与依据。'
      else if (!validProjection(fixture, refs, detail, payload))
        notice = '指标视图与固定依据不一致，已保留原文回答。'
      else answer = fenced
    }
  }
  if (calc) answer += `\n\n${fence('calculator', JSON.stringify(fixed.calc.widget))}`
  const content = (text: string): ChatAnswerContent => ({
    answer: text,
    citations: refs,
    as_of: '2026-12-21',
    evidence_review:
      id === 'GAP'
        ? { state: 'insufficient', notes: ['欠缺罚款依据。'] }
        : { state: 'linked', notes: [] },
  })
  return {
    question: questions[id],
    metric,
    calc,
    notice,
    final: content(answer),
    paragraph: content(metric && mode === 'D' ? approved : calc ? fixture : answer),
    draft:
      (mode === 'A' ? table : mode === 'B' ? fenced : fixture) +
      (mode === 'D' && intent ? '\n' + intent : ''),
  }
}

// Joint, offline experiment only: apply a verified article's presentation hint
// to the *same* terminal body and snapshot. Untrusted input never enters here.
// On failure leave delivery unchanged; do not reconstruct other source facts.
export function projectQuote(record: typeof import('../../docs/finoracle-study/perf-min.json')) {
  const { paragraph, done } = record
  const c = done.citations[0]
  const quote = `《${published.document.title}》第二十六条原文[1]\n\n> ${published.content.replaceAll('\n\n', '\n> ')}`
  const expected = items.map((i) => [i.label, i.value.replace(' ', '')])
  const canonical = JSON.stringify(expected)
  if (
    record.question !== questions.MIN ||
    done.status !== 'answered' ||
    done.evidence_review.state !== 'linked' ||
    done.evidence_review.notes.length ||
    done.checks.length !== 1 ||
    done.checks[0].state !== 'verified' ||
    done.checks[0].subject !== '第二十六条原文' ||
    JSON.stringify(done.checks[0].citations) !== '[1]' ||
    done.answer !== quote ||
    paragraph.text !== quote ||
    done.citations.length !== 1 ||
    !c ||
    c.number !== 1 ||
    c.kind !== 'chunk' ||
    c.document.title !== published.document.title ||
    c.article !== published.article ||
    c.version.document_number !== '国家金融监督管理总局令2023年第4号' ||
    c.version.version_note !== published.version.version_note ||
    c.version.validity_status !== 'effective' ||
    c.version.effective_date !== '2024-01-01' ||
    c.version.expiry_date !== null ||
    JSON.stringify(paragraph.citations) !== JSON.stringify(done.citations) ||
    !isChatVerifiedSummary(done.verified) ||
    done.verified.kind !== 'article' ||
    done.verified?.title !== c.article ||
    JSON.stringify(done.verified.metrics) !== canonical ||
    JSON.stringify(paragraph.verified) !== JSON.stringify(done.verified)
  )
    return null
  return { ...done, verified: done.verified, answer: fenced } as ChatAnswerContent
}

import { describe, expect, it } from 'vitest'
import {
  EMPTY_GRAPH,
  HUB_DEGREE,
  articleHead,
  citedDocumentIds,
  describeEdge,
  edgeWidth,
  filterGraph,
  mergeGraphs,
  missingDocuments,
  nodeCaption,
  nodeSize,
  pickLabels,
  relationCounts,
  toElements,
  type GraphEdge,
  type GraphNode,
  type GraphResponse,
  type RelationType,
} from './graph'
import type { ChatCitation } from './types'

const node = (id: string, patch: Partial<GraphNode> = {}): GraphNode => ({
  id,
  kind: id.startsWith('ext:') ? 'external' : 'document',
  title: `制度 ${id}`,
  category: null,
  issuer: null,
  validity_status: id.startsWith('ext:') ? null : 'effective',
  document_number: null,
  degree: 0,
  focus: false,
  ...patch,
})
const edge = (
  id: number,
  source: string,
  target: string,
  relation_type: RelationType = 'cites',
  patch: Partial<GraphEdge> = {},
): GraphEdge => ({
  id,
  source,
  target,
  relation_type,
  confidence: 60,
  mentions: 1,
  article: null,
  method: 'rule',
  confirmed: false,
  ...patch,
})
const graph = (nodes: GraphNode[], edges: GraphEdge[], patch: Partial<GraphResponse> = {}) => ({
  nodes,
  edges,
  truncated: false,
  center: null,
  ...patch,
})

describe('merging a neighbourhood into the current graph', () => {
  it('unions nodes and edges by id and recomputes degrees', () => {
    const base = graph([node('a', { focus: true }), node('b')], [edge(1, 'a', 'b')], {
      center: 'a',
    })
    const extra = graph(
      [node('b', { focus: true }), node('c'), node('ext:law')],
      [edge(1, 'a', 'b'), edge(2, 'b', 'c'), edge(3, 'b', 'ext:law', 'based_on')],
      { truncated: true, center: 'b' },
    )

    const merged = mergeGraphs(base, extra)

    expect(merged.edges.map((item) => item.id)).toEqual([1, 2, 3])
    expect(Object.fromEntries(merged.nodes.map((item) => [item.id, item.degree]))).toEqual({
      a: 1,
      b: 3,
      c: 1,
      'ext:law': 1,
    })
    // 已有节点保留关注标记；重新展开的节点不覆盖它；中心仍是最初的
    expect(merged.nodes.find((item) => item.id === 'a')?.focus).toBe(true)
    expect(merged.center).toBe('a')
    expect(merged.truncated).toBe(true)
  })

  it('does not mutate its inputs', () => {
    const base = graph([node('a')], [])
    const extra = graph([node('b')], [edge(1, 'a', 'b')])
    mergeGraphs(base, extra)
    expect(base.nodes).toHaveLength(1)
    expect(base.edges).toHaveLength(0)
  })
})

describe('hiding relation types', () => {
  const full = graph(
    [node('a', { focus: true }), node('b'), node('c'), node('d')],
    [edge(1, 'a', 'b', 'repeals'), edge(2, 'a', 'c', 'cites'), edge(3, 'c', 'd', 'cites')],
  )

  it('returns the same graph when nothing is hidden', () => {
    expect(filterGraph(full, new Set())).toBe(full)
  })

  it('drops the edges of hidden types and the nodes that lose every edge', () => {
    const shown = filterGraph(full, new Set<RelationType>(['cites']))
    expect(shown.edges.map((item) => item.id)).toEqual([1])
    expect(shown.nodes.map((item) => item.id)).toEqual(['a', 'b'])
    expect(shown.nodes.find((item) => item.id === 'a')?.degree).toBe(1)
  })

  it('keeps the focused document even when none of its relations remain', () => {
    const shown = filterGraph(full, new Set<RelationType>(['cites', 'repeals']))
    expect(shown.nodes.map((item) => item.id)).toEqual(['a'])
    expect(shown.edges).toEqual([])
  })

  it('counts relations by type', () => {
    expect(relationCounts(full)).toEqual({
      repeals: 1,
      amends: 0,
      based_on: 0,
      cites: 2,
      related: 0,
    })
  })
})

describe('what the answer cites', () => {
  it('lists each cited document once, in citation order', () => {
    const citation = (number: number, documentId: string) =>
      ({ number, document: { id: documentId, title: '', issuer: null } }) as ChatCitation
    expect(
      citedDocumentIds([citation(1, 'doc-b'), citation(2, 'doc-a'), citation(3, 'doc-b')]),
    ).toEqual(['doc-b', 'doc-a'])
    expect(citedDocumentIds([])).toEqual([])
  })
})

describe('documents the library is missing', () => {
  it('ranks the unpublished ones by how many documents cite them, then by pinyin', () => {
    const view = graph(
      [
        node('a'),
        node('ext:b', { title: '乙办法', degree: 1 }),
        node('ext:c', { title: '丙法', degree: 5 }),
        node('ext:d', { title: '丁条例', degree: 1 }),
      ],
      [],
    )
    expect(missingDocuments(view).map((item) => item.title)).toEqual(['丙法', '丁条例', '乙办法'])
  })
})

describe('node captions', () => {
  it('spells out state in words so it is never carried by the border alone', () => {
    expect(nodeCaption(node('a', { title: '甲办法' }))).toBe('甲办法')
    expect(nodeCaption(node('a', { title: '甲办法', validity_status: 'repealed' }))).toBe(
      '甲办法（已废止）',
    )
    expect(nodeCaption(node('a', { title: '甲办法', validity_status: 'amended' }))).toBe(
      '甲办法（已修订）',
    )
    expect(nodeCaption(node('ext:x', { title: '乙法' }))).toBe('乙法（未收录）')
  })

  it('truncates long titles but keeps the suffix', () => {
    const caption = nodeCaption(
      node('a', { title: '一二三四五六七八九十甲乙丙丁戊己庚辛', validity_status: 'repealed' }),
    )
    expect(caption).toBe('一二三四五六七八九十甲乙丙丁戊己…（已废止）')
  })
})

describe('mark sizes', () => {
  it('bounds node size so a hub does not cover its neighbours', () => {
    expect(nodeSize(0)).toBe(15)
    expect(nodeSize(10)).toBeGreaterThan(nodeSize(1))
    expect(nodeSize(10_000)).toBe(44)
  })

  it('thickens an edge with mentions up to a cap and keeps repeals prominent', () => {
    expect(edgeWidth({ mentions: 1, relation_type: 'cites' })).toBeCloseTo(1.1)
    expect(edgeWidth({ mentions: 64, relation_type: 'cites' })).toBe(3)
    expect(edgeWidth({ mentions: 1, relation_type: 'repeals' })).toBeGreaterThanOrEqual(2.4)
  })
})

describe('graph elements', () => {
  it('turns the response into cytoscape data with namespaced edge ids', () => {
    const view = graph(
      [node('a', { focus: true, degree: 1 }), node('ext:law', { degree: 1 })],
      [edge(7, 'a', 'ext:law', 'based_on', { mentions: 4 })],
    )
    const elements = toElements(view)
    expect(elements.nodes[0].data).toMatchObject({
      id: 'a',
      kind: 'document',
      focus: true,
      label: '制度 a',
    })
    expect(elements.nodes[1].data).toMatchObject({
      kind: 'external',
      label: '制度 ext:law（未收录）',
    })
    expect(elements.edges[0].data).toMatchObject({
      id: 'edge:7',
      edgeId: 7,
      source: 'a',
      target: 'ext:law',
      type: 'based_on',
      label: '依据',
    })
  })

  it('fades ordinary lines into hubs but never repeals or amendments', () => {
    const view = graph(
      [node('a', { degree: 3 }), node('b', { degree: 3 }), node('ext:law', { degree: HUB_DEGREE })],
      [
        edge(1, 'a', 'ext:law', 'cites'),
        edge(2, 'a', 'ext:law', 'repeals'),
        edge(3, 'a', 'ext:law', 'amends'),
        edge(4, 'a', 'b', 'cites'),
      ],
    )
    expect(toElements(view).edges.map((item) => item.data.faded)).toEqual([
      true,
      false,
      false,
      false,
    ])
  })

  it('describes an edge with its endpoints and relation name', () => {
    const view = graph([node('a'), node('b')], [edge(1, 'a', 'b', 'repeals')])
    const described = describeEdge(view, view.edges[0])
    expect(described.label).toBe('废止')
    expect(described.source?.id).toBe('a')
    expect(described.target?.id).toBe('b')
  })

  it('has an empty graph to start from', () => {
    expect(EMPTY_GRAPH).toEqual({ nodes: [], edges: [], truncated: false, center: null })
  })
})

describe('counting citations per article', () => {
  it('folds paragraphs and items into the article they belong to', () => {
    expect(articleHead('第四十六条')).toBe('第四十六条')
    expect(articleHead('第四十六条第二款')).toBe('第四十六条')
    expect(articleHead('第 四十六 条 第二款第三项')).toBe('第四十六条')
    expect(articleHead('附则')).toBeNull()
    expect(articleHead('')).toBeNull()
    expect(articleHead(null)).toBeNull()
    expect(articleHead(undefined)).toBeNull()
  })
})

describe('choosing which labels to show', () => {
  const at = (id: string, x: number, y: number, rank: number, extra: { must?: boolean } = {}) => ({
    id,
    x,
    y,
    radius: 10,
    rank,
    text: '国家金融监督管理总局',
    ...extra,
  })

  it('puts the more important name first and drops one that would overlap it', () => {
    const shown = pickLabels([at('small', 100, 100, 1), at('hub', 110, 100, 9)])
    expect([...shown]).toEqual(['hub'])
  })

  it('shows both names once there is room for them', () => {
    expect(pickLabels([at('a', 100, 100, 1), at('b', 400, 100, 9)])).toEqual(new Set(['a', 'b']))
  })

  it('always shows the names that must be shown, and they take their place first', () => {
    const items = [
      at('hub', 100, 100, 9),
      at('chosen', 105, 100, 0, { must: true }),
      at('also', 110, 100, 0, { must: true }),
    ]
    expect(pickLabels(items)).toEqual(new Set(['chosen', 'also']))
  })

  it('caps the number of names, keeping the most important', () => {
    const items = [1, 2, 3, 4].map((rank) => at(`n${rank}`, rank * 300, 100, rank))
    expect(pickLabels(items, { limit: 2 })).toEqual(new Set(['n4', 'n3']))
  })

  it('is deterministic for equal importance', () => {
    expect([...pickLabels([at('b', 0, 0, 1), at('a', 5, 0, 1)])]).toEqual(['a'])
  })
})

import cytoscape, { type Core, type ElementDefinition, type StylesheetStyle } from 'cytoscape'
import fcose from 'cytoscape-fcose'
import { Maximize2, ZoomIn, ZoomOut } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { toElements, type GraphResponse } from '../lib/graph'

cytoscape.use(fcose)

export type GraphSelection = { type: 'node'; id: string } | { type: 'edge'; id: number }

interface Palette {
  ink: string
  inkSecondary: string
  inkSubtle: string
  surface: string
  focus: string
  danger: string
  font: string
}

// 颜色取自页面令牌，明暗主题切换时重新读取；图本身不自带一套配色。
function readPalette(element: HTMLElement): Palette {
  const css = getComputedStyle(element)
  const read = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback
  return {
    ink: read('--kg-ink', '#161616'),
    inkSecondary: read('--kg-ink-secondary', '#383838'),
    inkSubtle: read('--kg-ink-subtle', '#737373'),
    surface: read('--kg-surface', '#ffffff'),
    focus: read('--kg-focus', '#fffa00'),
    danger: read('--kg-danger', '#b84a37'),
    font: css.fontFamily,
  }
}

/**
 * 关系类型同时用线型、箭头形状、粗细与颜色区分，只有“废止”使用保留的警示色，
 * 因此灰度或色觉差异下仍可分辨；图例与关系列表给出同样的信息。
 */
function buildStyle(p: Palette): StylesheetStyle[] {
  return [
    {
      selector: 'node',
      style: {
        'background-color': p.ink,
        'border-width': 2,
        'border-color': p.surface,
        width: 'data(size)',
        height: 'data(size)',
        label: 'data(label)',
        color: p.ink,
        'font-family': p.font,
        'font-size': 12,
        'text-valign': 'bottom',
        'text-margin-y': 5,
        'text-wrap': 'wrap',
        'text-max-width': '104px',
        'text-background-color': p.surface,
        'text-background-opacity': 0.88,
        'text-background-padding': '2px',
        // 节点很多、缩得很小时才隐藏标签；常规规模下标签始终可读
        'min-zoomed-font-size': 6,
      },
    },
    {
      selector: 'node[kind = "external"]',
      style: {
        'background-color': p.surface,
        'border-style': 'dashed',
        'border-width': 1.6,
        'border-color': p.inkSubtle,
        color: p.inkSecondary,
      },
    },
    {
      selector: 'node[validity = "repealed"]',
      style: { 'border-style': 'dashed', 'border-color': p.inkSubtle, opacity: 0.6 },
    },
    {
      selector: 'node[validity = "amended"]',
      style: { 'border-style': 'double', 'border-width': 4, 'border-color': p.inkSubtle },
    },
    {
      selector: 'node[?focus]',
      style: {
        'background-color': p.focus,
        'border-style': 'solid',
        'border-color': p.ink,
        'border-width': 2.5,
      },
    },
    {
      selector: 'node.selected',
      style: { 'border-style': 'solid', 'border-color': p.ink, 'border-width': 4, opacity: 1 },
    },
    {
      selector: 'edge',
      style: {
        width: 'data(width)',
        'curve-style': 'bezier',
        'line-color': p.inkSubtle,
        'target-arrow-color': p.inkSubtle,
        'target-arrow-shape': 'vee',
        'arrow-scale': 0.9,
        'font-family': p.font,
        'font-size': 10,
        color: p.ink,
        'text-background-color': p.surface,
        'text-background-opacity': 0.92,
        'text-background-padding': '2px',
        'text-rotation': 'autorotate',
      },
    },
    {
      selector: 'edge[type = "based_on"]',
      style: { 'line-color': p.ink, 'target-arrow-color': p.ink, 'target-arrow-shape': 'triangle' },
    },
    {
      selector: 'edge[type = "amends"]',
      style: {
        'line-color': p.inkSecondary,
        'target-arrow-color': p.inkSecondary,
        'target-arrow-shape': 'diamond',
        'line-style': 'dashed',
      },
    },
    {
      selector: 'edge[type = "repeals"]',
      style: {
        'line-color': p.danger,
        'target-arrow-color': p.danger,
        'target-arrow-shape': 'tee',
      },
    },
    {
      selector: 'edge[type = "related"]',
      style: { 'line-style': 'dotted', 'target-arrow-shape': 'none' },
    },
    {
      selector: 'edge.selected, edge.hover',
      style: { label: 'data(label)', 'z-index': 10 },
    },
    {
      selector: 'edge.selected',
      style: { width: 4, 'z-index': 11 },
    },
    { selector: '.dim', style: { opacity: 0.16 } },
  ]
}

export function KnowledgeGraph({
  graph,
  selected,
  onSelect,
  onExpand,
  label,
  height = 440,
}: {
  graph: GraphResponse
  selected: GraphSelection | null
  onSelect: (selection: GraphSelection | null) => void
  // 双击制度节点时展开它的邻居
  onExpand?: (nodeId: string) => void
  // 图的文字说明，供读屏软件使用；等价的关系列表在图下方
  label: string
  height?: number
}) {
  const container = useRef<HTMLDivElement>(null)
  const cyRef = useRef<Core | null>(null)
  const handlers = useRef({ onSelect, onExpand })
  handlers.current = { onSelect, onExpand }
  const userMoved = useRef(false)

  useEffect(() => {
    const element = container.current
    if (!element) return
    const cy = cytoscape({
      container: element,
      style: buildStyle(readPalette(element)),
      minZoom: 0.2,
      maxZoom: 2.5,
      boxSelectionEnabled: false,
    })
    cyRef.current = cy

    cy.on('tap', 'node', (event) =>
      handlers.current.onSelect({ type: 'node', id: event.target.id() as string }),
    )
    cy.on('tap', 'edge', (event) =>
      handlers.current.onSelect({ type: 'edge', id: Number(event.target.data('edgeId')) }),
    )
    cy.on('tap', (event) => {
      if (event.target === cy) handlers.current.onSelect(null)
    })
    cy.on('dbltap', 'node[kind = "document"]', (event) =>
      handlers.current.onExpand?.(event.target.id() as string),
    )
    cy.on('mouseover', 'node', (event) => {
      cy.elements().not(event.target.closedNeighborhood()).addClass('dim')
    })
    cy.on('mouseout', 'node', () => cy.elements().removeClass('dim'))
    cy.on('mouseover', 'edge', (event) => event.target.addClass('hover'))
    cy.on('mouseout', 'edge', (event) => event.target.removeClass('hover'))

    const scheme = window.matchMedia('(prefers-color-scheme: dark)')
    const restyle = () => cy.style(buildStyle(readPalette(element)))
    scheme.addEventListener('change', restyle)
    // 用户手动平移或缩放之前，面板宽度变化（如打开详情栏）后重新适配画布
    cy.on('userpanning userzooming', () => {
      userMoved.current = true
    })
    const observer = new ResizeObserver(() => {
      cy.resize()
      if (!userMoved.current && cy.elements().nonempty()) cy.fit(undefined, 28)
    })
    observer.observe(element)

    return () => {
      scheme.removeEventListener('change', restyle)
      observer.disconnect()
      cy.destroy()
      cyRef.current = null
    }
  }, [])

  // 增量更新：只增删变化的元素，已有节点保留位置，展开邻居时画面不跳。
  useEffect(() => {
    const cy = cyRef.current
    if (!cy) return
    const wanted = toElements(graph)
    const wantedIds = new Set(
      [...wanted.nodes, ...wanted.edges].map((item) => String(item.data.id)),
    )
    const hadElements = cy.elements().nonempty()
    const existing = new Set(cy.elements().map((item) => item.id()))

    const additions: ElementDefinition[] = [...wanted.nodes, ...wanted.edges].filter(
      (item) => !existing.has(String(item.data.id)),
    ) as ElementDefinition[]
    const removals = cy.elements().filter((item) => !wantedIds.has(item.id()))

    // 新节点先放在与它相连的已有节点旁边，避免全部堆在原点
    for (const item of additions) {
      if ('source' in item.data) continue
      const link = wanted.edges.find(
        (edge) =>
          (edge.data.source === item.data.id && existing.has(String(edge.data.target))) ||
          (edge.data.target === item.data.id && existing.has(String(edge.data.source))),
      )
      if (!link) continue
      const anchorId = String(
        link.data.source === item.data.id ? link.data.target : link.data.source,
      )
      const { x, y } = cy.getElementById(anchorId).position()
      item.position = { x: x + (Math.random() - 0.5) * 80, y: y + (Math.random() - 0.5) * 80 }
    }

    cy.batch(() => {
      removals.remove()
      cy.add(additions)
      for (const item of [...wanted.nodes, ...wanted.edges]) {
        if (existing.has(String(item.data.id)))
          cy.getElementById(String(item.data.id)).data(item.data)
      }
    })
    if (additions.length === 0 && removals.empty()) return

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    // 布局会重新适配画布，之后才算是用户的平移与缩放
    userMoved.current = false
    cy.layout({
      name: 'fcose',
      quality: 'default',
      randomize: !hadElements,
      animate: hadElements && !reduceMotion,
      animationDuration: 350,
      fit: true,
      padding: 28,
      nodeDimensionsIncludeLabels: true,
      packComponents: true,
      idealEdgeLength: 80,
      nodeRepulsion: 5500,
    } as unknown as cytoscape.LayoutOptions).run()
  }, [graph])

  useEffect(() => {
    const cy = cyRef.current
    if (!cy) return
    cy.elements().removeClass('selected')
    if (!selected) return
    cy.getElementById(selected.type === 'node' ? selected.id : `edge:${selected.id}`).addClass(
      'selected',
    )
  }, [selected, graph])

  function zoom(factor: number) {
    const cy = cyRef.current
    if (!cy) return
    cy.zoom({
      level: cy.zoom() * factor,
      renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
    })
  }

  return (
    <div className="kg-wrap" style={{ height }}>
      <div ref={container} className="kg-canvas" role="img" aria-label={label} />
      <div className="kg-toolbar" role="group" aria-label="图缩放">
        <button type="button" className="icon-button" aria-label="放大" onClick={() => zoom(1.25)}>
          <ZoomIn size={16} aria-hidden="true" />
        </button>
        <button type="button" className="icon-button" aria-label="缩小" onClick={() => zoom(0.8)}>
          <ZoomOut size={16} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="icon-button"
          aria-label="适应画布"
          onClick={() => cyRef.current?.fit(undefined, 28)}
        >
          <Maximize2 size={15} aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}

export default KnowledgeGraph

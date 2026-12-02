import cytoscape, {
  type Core,
  type ElementDefinition,
  type NodeSingular,
  type StylesheetStyle,
} from 'cytoscape'
import { Maximize2, ZoomIn, ZoomOut } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { ForceLayout, type Point } from '../lib/forceLayout'
import { nodeSize, pickLabels, toElements, type GraphResponse } from '../lib/graph'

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
 *
 * 视觉层次：平时关系线很淡、只标最重要的制度，悬停或选中一个制度时，它和邻居变清晰、
 * 其余淡出（Obsidian 图谱的做法），重要的关系（废止、修订）比引用更显眼。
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
        label: '',
        color: p.ink,
        'font-family': p.font,
        'font-size': 12,
        'text-valign': 'bottom',
        'text-margin-y': 6,
        'text-wrap': 'wrap',
        'text-max-width': '112px',
        // 文字描边代替底色方块：叠在线上也清楚，又不会盖住后面的节点
        'text-outline-color': p.surface,
        'text-outline-width': 3,
        'text-outline-opacity': 0.95,
        // 去掉 cytoscape 按下时默认的灰色方块高亮，状态由大小、描边和淡出表达
        'overlay-opacity': 0,
        // 悬停与淡出带一点弹性，节点像被轻轻“按”了一下
        'transition-property': 'opacity, width, height, border-width, underlay-opacity',
        'transition-duration': 420,
        // cytoscape 支持 spring(张力, 摩擦)，类型声明里没有
        'transition-timing-function': 'spring(320, 17)' as never,
      },
    },
    {
      selector: 'node.labeled, node.selected, node[?focus]',
      style: { label: 'data(label)' },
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
        'underlay-color': p.focus,
        'underlay-padding': 8,
        'underlay-opacity': 0.4,
        'underlay-shape': 'ellipse',
      },
    },
    {
      selector: 'node.hover',
      style: {
        width: 'data(hoverSize)',
        height: 'data(hoverSize)',
        'z-index': 20,
        'underlay-color': p.inkSubtle,
        'underlay-padding': 6,
        'underlay-opacity': 0.22,
        'underlay-shape': 'ellipse',
      },
    },
    {
      selector: 'node.hl',
      style: { 'z-index': 10 },
    },
    {
      selector: 'node.selected',
      style: {
        'border-style': 'solid',
        'border-color': p.ink,
        'border-width': 4,
        opacity: 1,
        'underlay-color': p.ink,
        'underlay-padding': 7,
        'underlay-opacity': 0.18,
        'underlay-shape': 'ellipse',
        'z-index': 30,
      },
    },
    {
      selector: 'edge',
      style: {
        width: 'data(width)',
        'curve-style': 'bezier',
        'control-point-step-size': 26,
        'line-color': p.inkSubtle,
        'target-arrow-color': p.inkSubtle,
        'target-arrow-shape': 'vee',
        'arrow-scale': 0.8,
        'line-cap': 'round',
        opacity: 0.4,
        'overlay-opacity': 0,
        'font-family': p.font,
        'font-size': 10,
        color: p.ink,
        'text-background-color': p.surface,
        'text-background-opacity': 0.92,
        'text-background-padding': '2px',
        'text-rotation': 'autorotate',
        'transition-property': 'opacity, width',
        'transition-duration': 220,
        'transition-timing-function': 'ease-out',
      },
    },
    {
      selector: 'edge[type = "based_on"]',
      style: {
        'line-color': p.ink,
        'target-arrow-color': p.ink,
        'target-arrow-shape': 'triangle',
        opacity: 0.55,
      },
    },
    {
      selector: 'edge[type = "amends"]',
      style: {
        'line-color': p.inkSecondary,
        'target-arrow-color': p.inkSecondary,
        'target-arrow-shape': 'diamond',
        'line-style': 'dashed',
        opacity: 0.85,
      },
    },
    {
      selector: 'edge[type = "repeals"]',
      style: {
        'line-color': p.danger,
        'target-arrow-color': p.danger,
        'target-arrow-shape': 'tee',
        opacity: 1,
      },
    },
    {
      selector: 'edge[type = "related"]',
      style: { 'line-style': 'dotted', 'target-arrow-shape': 'none', opacity: 0.45 },
    },
    { selector: 'edge[?faded]', style: { opacity: 0.2 } },
    {
      selector: 'edge.hl',
      style: { opacity: 1, width: 'data(boldWidth)', 'z-index': 9 },
    },
    {
      selector: 'edge.selected, edge.hover',
      style: { label: 'data(label)', 'z-index': 10, opacity: 1 },
    },
    {
      selector: 'edge.selected',
      style: { width: 4, 'z-index': 11 },
    },
    { selector: '.dim', style: { opacity: 0.1, 'text-opacity': 0 } },
  ]
}

// 标签总数的上限：小图全部显示；大图按缩放级别逐步增加，缩小时只留枢纽
const labelLimit = (count: number, zoom: number) =>
  count <= 14 ? count : Math.max(8, Math.ceil(count * Math.min(1, zoom * 0.3)))

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value))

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
  const layoutRef = useRef<ForceLayout | null>(null)
  const handlers = useRef({ onSelect, onExpand })
  handlers.current = { onSelect, onExpand }
  const userMoved = useRef(false)
  // 布局展开期间镜头跟着整张图缓缓拉远，稳定后停下
  const following = useRef(false)
  const refreshLabels = useRef<() => void>(() => undefined)

  useEffect(() => {
    const element = container.current
    if (!element) return
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const cy = cytoscape({
      container: element,
      style: buildStyle(readPalette(element)),
      minZoom: 0.2,
      maxZoom: 2.5,
      boxSelectionEnabled: false,
    })
    cyRef.current = cy

    function follow() {
      if (!following.current || userMoved.current) return
      const nodes = cy.nodes()
      const width = cy.width()
      const height = cy.height()
      if (nodes.empty() || width === 0 || height === 0) return
      const box = nodes.boundingBox({ includeLabels: false, includeOverlays: false })
      const padding = 40
      const zoom = clamp(
        Math.min(
          (width - 2 * padding) / Math.max(box.w, 1),
          (height - 2 * padding) / Math.max(box.h, 1),
        ),
        cy.minZoom(),
        1.15,
      )
      const pan = {
        x: width / 2 - zoom * (box.x1 + box.w / 2),
        y: height / 2 - zoom * (box.y1 + box.h / 2),
      }
      const rate = 0.16
      const now = cy.pan()
      cy.viewport({
        zoom: cy.zoom() + (zoom - cy.zoom()) * rate,
        pan: { x: now.x + (pan.x - now.x) * rate, y: now.y + (pan.y - now.y) * rate },
      })
    }

    function place(positions: ReadonlyMap<string, Point>) {
      cy.batch(() => {
        cy.nodes().forEach((node) => {
          const point = positions.get(node.id())
          if (point) node.position(point)
        })
      })
    }

    // 标签的字号按屏幕像素算（缩放时在图坐标里反向补偿），再按重要程度避让着放：
    // 与 Obsidian、Gephi 一样，缩小时只剩枢纽的名字，放大后才出现更多
    const LABEL_SIZE = 11
    const LABEL_WIDTH = 112
    let labelFrame = 0
    let hovered: NodeSingular | null = null
    let sinceLabels = 0
    function relabel() {
      const zoom = cy.zoom()
      const nodes = cy.nodes()
      // 悬停时只在悬停的节点和它的邻居之间挑标签，其余淡出、不标
      const scope = hovered ? hovered.closedNeighborhood().nodes() : nodes
      const shown = pickLabels(
        scope.map((node) => {
          const position = node.renderedPosition()
          return {
            id: node.id(),
            x: position.x,
            y: position.y,
            radius: node.renderedWidth() / 2,
            rank: Number(node.data('degree')) || 0,
            text: String(node.data('label')),
            must: node === hovered || Boolean(node.data('focus')) || node.hasClass('selected'),
          }
        }),
        {
          fontSize: LABEL_SIZE,
          maxWidth: LABEL_WIDTH,
          limit: hovered ? Infinity : labelLimit(nodes.length, zoom),
        },
      )
      cy.batch(() => {
        nodes.style({
          'font-size': LABEL_SIZE / zoom,
          'text-max-width': `${LABEL_WIDTH / zoom}px`,
          'text-outline-width': 3 / zoom,
          'text-margin-y': 5 / zoom,
        })
        nodes.forEach((node) => {
          node.toggleClass('labeled', shown.has(node.id()))
        })
      })
    }
    refreshLabels.current = () => {
      cancelAnimationFrame(labelFrame)
      labelFrame = requestAnimationFrame(relabel)
    }
    cy.on('zoom viewport', () => refreshLabels.current())
    cy.on('drag', () => refreshLabels.current())

    const layout = new ForceLayout((positions) => {
      place(positions)
      if (!reduceMotion) {
        follow()
        if (layoutRef.current && layoutRef.current.alpha() < 0.04) following.current = false
      }
      // 节点在动，标签的取舍每隔几帧重算一次
      sinceLabels += 1
      if (sinceLabels >= 6) {
        sinceLabels = 0
        refreshLabels.current()
      }
    }, !reduceMotion)
    layoutRef.current = layout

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

    // 拖动：节点被钉在手下，模拟保持活跃，邻居被弹簧拉着走；松手后弹回
    cy.on('grab', 'node', (event) => {
      following.current = false
      layout.grab(event.target.id() as string, event.target.position())
    })
    cy.on('drag', 'node', (event) =>
      layout.drag(event.target.id() as string, event.target.position()),
    )
    cy.on('free', 'node', (event) => layout.release(event.target.id() as string))

    // 悬停：自己鼓一下，邻居和相连的关系保持清晰并显示名称，其余淡出
    cy.on('mouseover', 'node', (event) => {
      const node = event.target as NodeSingular
      const around = node.closedNeighborhood()
      cy.elements().not(around).addClass('dim')
      around.addClass('hl')
      node.addClass('hover')
      hovered = node
      refreshLabels.current()
    })
    cy.on('mouseout', 'node', () => {
      cy.elements().removeClass('dim').removeClass('hl').removeClass('hover')
      hovered = null
      refreshLabels.current()
    })
    cy.on('mouseover', 'edge', (event) => event.target.addClass('hover'))
    cy.on('mouseout', 'edge', (event) => event.target.removeClass('hover'))

    const scheme = window.matchMedia('(prefers-color-scheme: dark)')
    const restyle = () => cy.style(buildStyle(readPalette(element)))
    scheme.addEventListener('change', restyle)
    // 用户手动平移或缩放之后，镜头不再自动调整
    cy.on('userpanning userzooming', () => {
      userMoved.current = true
      following.current = false
    })
    const observer = new ResizeObserver(() => {
      cy.resize()
      if (cy.height() > 0) layout.setAspect(cy.width() / cy.height())
      if (!userMoved.current && !following.current && cy.elements().nonempty())
        cy.fit(undefined, 28)
    })
    observer.observe(element)

    return () => {
      cancelAnimationFrame(labelFrame)
      scheme.removeEventListener('change', restyle)
      observer.disconnect()
      layout.stop()
      layoutRef.current = null
      cy.destroy()
      cyRef.current = null
    }
  }, [])

  // 增量更新：只增删变化的元素，已有节点保留位置与速度，展开邻居时画面不跳。
  useEffect(() => {
    const cy = cyRef.current
    const layout = layoutRef.current
    if (!cy || !layout) return
    const wanted = toElements(graph)
    const wantedIds = new Set(
      [...wanted.nodes, ...wanted.edges].map((item) => String(item.data.id)),
    )
    const existing = new Set(cy.elements().map((item) => item.id()))
    const additions: ElementDefinition[] = [...wanted.nodes, ...wanted.edges].filter(
      (item) => !existing.has(String(item.data.id)),
    ) as ElementDefinition[]
    const removals = cy.elements().filter((item) => !wantedIds.has(item.id()))

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    layout.update(
      graph.nodes.map((node) => ({ id: node.id, size: nodeSize(node.degree) })),
      graph.edges.map((edge) => ({
        id: `edge:${edge.id}`,
        source: edge.source,
        target: edge.target,
        type: edge.relation_type,
      })),
    )
    const positions = layout.positions()
    for (const item of additions) {
      if ('source' in item.data) continue
      item.position = positions.get(String(item.data.id))
    }

    let added: cytoscape.CollectionReturnValue | null = null
    cy.batch(() => {
      removals.remove()
      added = cy.add(additions)
      for (const item of [...wanted.nodes, ...wanted.edges]) {
        if (existing.has(String(item.data.id)))
          cy.getElementById(String(item.data.id)).data(item.data)
      }
      // 不做动画时布局已同步算好，已有节点也要挪到新位置
      if (reduceMotion) {
        cy.nodes().forEach((node) => {
          const point = positions.get(node.id())
          if (point) node.position(point)
        })
      }
    })
    if (additions.length === 0 && removals.empty()) return

    if (reduceMotion) {
      if (!userMoved.current) cy.fit(undefined, 28)
    } else {
      // 新节点从一个点“弹”出来；镜头随图展开缓缓拉远
      const fresh = (added as cytoscape.CollectionReturnValue | null)?.nodes()
      fresh?.forEach((node) => {
        const size = Number(node.data('size'))
        node.style({ width: 3, height: 3 })
        node.animate(
          { style: { width: size, height: size } },
          {
            duration: 700,
            easing: 'spring(260, 15)' as never,
            complete: () => {
              node.removeStyle('width height')
            },
          },
        )
      })
      following.current = !userMoved.current
    }
    refreshLabels.current()
  }, [graph])

  useEffect(() => {
    const cy = cyRef.current
    if (!cy) return
    cy.elements().removeClass('selected')
    if (selected) {
      cy.getElementById(selected.type === 'node' ? selected.id : `edge:${selected.id}`).addClass(
        'selected',
      )
    }
    refreshLabels.current()
  }, [selected, graph])

  function zoom(factor: number) {
    const cy = cyRef.current
    if (!cy) return
    following.current = false
    cy.animate(
      {
        zoom: {
          level: clamp(cy.zoom() * factor, cy.minZoom(), cy.maxZoom()),
          renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
        },
      },
      { duration: 220, easing: 'ease-out' },
    )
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
          onClick={() => {
            following.current = false
            userMoved.current = false
            cyRef.current?.animate(
              { fit: { eles: cyRef.current.elements(), padding: 28 } },
              { duration: 320, easing: 'ease-out' },
            )
          }}
        >
          <Maximize2 size={15} aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}

export default KnowledgeGraph

import {
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  type ForceLink,
  type Simulation,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from 'd3-force'

/**
 * 关系图的弹性力导向布局。做法参考 Obsidian 的图谱视图与 force-graph：持续运行的
 * d3-force 物理模拟，节点互相排斥、连线像弹簧，拖动一个节点时邻居被拉着走，松手后弹回；
 * 与 cytoscape 的一次性静态布局（fcose）相比，枢纽节点周围会自然散开，不会糊成一团。
 *
 * 本文件不依赖 cytoscape 与 DOM，位置通过回调交给画图的一层。
 */

export interface LayoutNode {
  id: string
  size: number
}

export interface LayoutLink {
  id: string
  source: string
  target: string
  type: string
}

export interface Point {
  x: number
  y: number
}

interface SimNode extends SimulationNodeDatum {
  id: string
  size: number
  // 在当前显示的关系里连了几条；决定排斥力与弹簧强度
  weight: number
}

type Weighted = Pick<SimNode, 'size' | 'weight'>

interface SimLink extends SimulationLinkDatum<SimNode> {
  id: string
  type: string
}

// “相关”是推断出来的弱关系：弹簧松、拉得远，不把本来不相干的制度拽到一起
const WEAK_TYPES = new Set(['related'])
const SETTLE_TICKS = 320
// 向中心的引力；孤立的节点和小团不会漂到画面之外
const GRAVITY = 0.075

/**
 * 弹簧的自然长度：两端节点越大越长，弱关系更长。连得越多的一端越长——几十条线辐射出去，
 * 圆周得够长才摆得下，否则枢纽周围会挤成一团。
 */
export function linkDistance(source: Weighted, target: Weighted, type: string): number {
  const crowd = 9 * Math.sqrt(Math.max(source.weight, target.weight))
  const base = 52 + (source.size + target.size) / 2 + crowd
  return WEAK_TYPES.has(type) ? base + 70 : base
}

/** 弹簧强度：连得越多的一端越不容易被拉动（d3 的默认做法），弱关系再减半。 */
export function linkStrength(source: Weighted, target: Weighted, type: string): number {
  const shared = 1 / Math.max(1, Math.min(source.weight, target.weight))
  const strength = Math.min(0.85, Math.max(0.14, shared))
  return WEAK_TYPES.has(type) ? Math.min(strength, 0.06) : strength
}

/** 排斥力：连接越多越强，让枢纽周围留出空间。 */
export function charge(node: Pick<Weighted, 'weight'>): number {
  return -(78 + 40 * Math.sqrt(node.weight))
}

// 确定性的伪随机，让同样的图每次展开得一样（也便于测试）
function jitter(seed: number): number {
  const value = Math.sin(seed * 12.9898) * 43758.5453
  return (value - Math.floor(value)) * 2 - 1
}

export class ForceLayout {
  private readonly simulation: Simulation<SimNode, SimLink>
  private readonly linkForce: ForceLink<SimNode, SimLink>
  private readonly gravityX = forceX<SimNode>(0).strength(GRAVITY)
  private readonly gravityY = forceY<SimNode>(0).strength(GRAVITY)
  private readonly byId = new Map<string, SimNode>()
  private nodes: SimNode[] = []
  private links: SimLink[] = []
  private counter = 0

  /**
   * @param onTick 每个动画帧调用一次，参数是全部节点的位置
   * @param animate false 时不做动画（偏好减少动态效果）：更新时直接算到稳定，拖动不带动邻居
   */
  constructor(
    private readonly onTick: (positions: ReadonlyMap<string, Point>) => void,
    private readonly animate = true,
  ) {
    this.linkForce = forceLink<SimNode, SimLink>([])
      .id((node) => node.id)
      .distance((link) => linkDistance(link.source as SimNode, link.target as SimNode, link.type))
      .strength((link) => linkStrength(link.source as SimNode, link.target as SimNode, link.type))
    this.simulation = forceSimulation<SimNode, SimLink>([])
      .force('link', this.linkForce)
      .force('charge', forceManyBody<SimNode>().strength(charge).distanceMax(460).theta(0.9))
      .force(
        'collide',
        forceCollide<SimNode>((node) => node.size / 2 + 5)
          .strength(0.9)
          .iterations(2),
      )
      // 向中心的微弱引力：孤立的节点和小团不会漂到画面之外
      .force('x', this.gravityX)
      .force('y', this.gravityY)
      // 速度衰减比默认（0.4）小：节点冲过平衡点再弹回来，这是“Q 弹”的来源
      .velocityDecay(0.3)
      .alphaDecay(0.02)
      .alphaMin(0.003)
      .stop()
    this.simulation.on('tick', () => this.onTick(this.positions()))
  }

  /**
   * 画布是宽的就让图向两侧铺开：横向的引力更弱、纵向更强，布局的外形跟画布一致，
   * 不会缩在中间留出大片空白。
   */
  setAspect(aspect: number): void {
    const ratio = Math.min(2.4, Math.max(0.5, aspect))
    this.gravityX.strength(GRAVITY / ratio)
    this.gravityY.strength(GRAVITY * ratio)
    if (this.animate && this.nodes.length > 0 && this.simulation.alpha() < 0.1) {
      this.simulation.alpha(0.3).restart()
    }
  }

  positions(): Map<string, Point> {
    return new Map(this.nodes.map((node) => [node.id, { x: node.x ?? 0, y: node.y ?? 0 }]))
  }

  alpha(): number {
    return this.simulation.alpha()
  }

  /**
   * 换一张图：已有节点保留位置与速度，新节点放在与它相连的已有节点旁边（没有就按默认的螺旋
   * 排布，从中心向外“绽开”），随后重新加热模拟。
   */
  update(nodes: readonly LayoutNode[], links: readonly LayoutLink[]): void {
    const wanted = new Set(nodes.map((node) => node.id))
    const weight = new Map<string, number>()
    for (const link of links) {
      weight.set(link.source, (weight.get(link.source) ?? 0) + 1)
      weight.set(link.target, (weight.get(link.target) ?? 0) + 1)
    }
    const hadNodes = this.nodes.length > 0

    for (const id of [...this.byId.keys()]) if (!wanted.has(id)) this.byId.delete(id)
    const fresh: SimNode[] = []
    for (const node of nodes) {
      const known = this.byId.get(node.id)
      if (known) {
        known.size = node.size
        known.weight = weight.get(node.id) ?? 0
        continue
      }
      const created: SimNode = { id: node.id, size: node.size, weight: weight.get(node.id) ?? 0 }
      this.byId.set(node.id, created)
      fresh.push(created)
    }
    if (hadNodes) {
      for (const node of fresh) {
        const neighbour = links
          .map((link) =>
            link.source === node.id ? link.target : link.target === node.id ? link.source : null,
          )
          .map((id) => (id ? this.byId.get(id) : undefined))
          .find((other) => other && other !== node && other.x !== undefined)
        if (!neighbour) continue
        this.counter += 1
        node.x = (neighbour.x ?? 0) + jitter(this.counter) * 36
        node.y = (neighbour.y ?? 0) + jitter(this.counter + 0.5) * 36
      }
    }

    this.nodes = nodes.map((node) => this.byId.get(node.id) as SimNode)
    this.links = links
      .filter((link) => wanted.has(link.source) && wanted.has(link.target))
      .map((link) => ({ id: link.id, source: link.source, target: link.target, type: link.type }))
    this.simulation.nodes(this.nodes)
    this.linkForce.links(this.links)

    if (this.animate) {
      // 第一次从头展开；之后只轻轻加热，已有的布局不会被打乱
      this.simulation.alpha(hadNodes ? 0.5 : 1).restart()
    } else {
      this.settle()
    }
  }

  /** 同步算到稳定，不做动画。 */
  settle(ticks = SETTLE_TICKS): void {
    this.simulation.stop()
    this.simulation.alpha(1)
    for (let step = 0; step < ticks; step += 1) this.simulation.tick()
    this.simulation.alpha(0)
    this.onTick(this.positions())
  }

  /** 按住节点：钉在手指下，并让模拟保持活跃，邻居随之被拉动。 */
  grab(id: string, point: Point): void {
    const node = this.byId.get(id)
    if (!node) return
    node.fx = point.x
    node.fy = point.y
    if (this.animate) this.simulation.alphaTarget(0.3).restart()
  }

  drag(id: string, point: Point): void {
    const node = this.byId.get(id)
    if (!node) return
    node.fx = point.x
    node.fy = point.y
    if (!this.animate) {
      node.x = point.x
      node.y = point.y
      this.onTick(this.positions())
    }
  }

  /** 松手：解除固定，节点被弹簧拉回平衡位置。 */
  release(id: string): void {
    const node = this.byId.get(id)
    if (!node) return
    if (!this.animate) {
      // 不做动画时节点就留在松手处
      node.x = node.fx ?? node.x
      node.y = node.fy ?? node.y
    }
    node.fx = null
    node.fy = null
    this.simulation.alphaTarget(0)
    if (this.animate) this.simulation.alpha(Math.max(this.simulation.alpha(), 0.35)).restart()
  }

  stop(): void {
    this.simulation.stop()
    this.simulation.on('tick', null)
  }
}

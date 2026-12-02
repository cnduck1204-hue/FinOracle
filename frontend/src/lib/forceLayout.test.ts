import { describe, expect, it } from 'vitest'
import {
  ForceLayout,
  charge,
  linkDistance,
  linkStrength,
  type LayoutLink,
  type LayoutNode,
  type Point,
} from './forceLayout'

const node = (id: string, size = 20): LayoutNode => ({ id, size })
const link = (id: string, source: string, target: string, type = 'cites'): LayoutLink => ({
  id,
  source,
  target,
  type,
})

/** 一个枢纽连着 spokes 个叶子，另有几个孤立的节点。 */
function hubGraph(spokes = 24, loose = 3) {
  const nodes = [node('hub', 40)]
  const links: LayoutLink[] = []
  for (let index = 0; index < spokes; index += 1) {
    nodes.push(node(`leaf${index}`, 16))
    links.push(link(`e${index}`, `leaf${index}`, 'hub'))
  }
  for (let index = 0; index < loose; index += 1) nodes.push(node(`loose${index}`, 16))
  return { nodes, links }
}

// animate=false 时更新即同步算到稳定，位置通过回调给出
function layoutWithoutMotion() {
  let last = new Map<string, Point>()
  const layout = new ForceLayout((positions) => {
    last = new Map(positions)
  }, false)
  return { layout, positions: () => last }
}

const distance = (a: Point, b: Point) => Math.hypot(a.x - b.x, a.y - b.y)

describe('the force layout', () => {
  it('spreads the neighbours of a hub around it instead of piling them up', () => {
    const { nodes, links } = hubGraph()
    const { layout, positions } = layoutWithoutMotion()
    layout.update(nodes, links)

    const placed = positions()
    const hub = placed.get('hub')!
    const leaves = [...placed.entries()].filter(([id]) => id.startsWith('leaf'))
    for (const [, point] of leaves) expect(distance(point, hub)).toBeGreaterThan(40)
    let closest = Infinity
    leaves.forEach(([, a], index) => {
      for (const [, b] of leaves.slice(index + 1)) closest = Math.min(closest, distance(a, b))
    })
    expect(closest).toBeGreaterThan(12)
  })

  it('keeps every node, isolated ones included, in a bounded area', () => {
    const { nodes, links } = hubGraph(40, 6)
    const { layout, positions } = layoutWithoutMotion()
    layout.update(nodes, links)
    for (const point of positions().values()) {
      expect(Number.isFinite(point.x) && Number.isFinite(point.y)).toBe(true)
      expect(Math.hypot(point.x, point.y)).toBeLessThan(900)
    }
  })

  it('lays the same graph out the same way every time', () => {
    const run = () => {
      const { nodes, links } = hubGraph()
      const { layout, positions } = layoutWithoutMotion()
      layout.update(nodes, links)
      return [...positions().entries()]
    }
    expect(run()).toEqual(run())
  })

  it('makes room sideways when the canvas is wide', () => {
    const shape = (aspect: number) => {
      const { nodes, links } = hubGraph(30, 6)
      const { layout, positions } = layoutWithoutMotion()
      layout.setAspect(aspect)
      layout.update(nodes, links)
      const points = [...positions().values()]
      const width = Math.max(...points.map((p) => p.x)) - Math.min(...points.map((p) => p.x))
      const height = Math.max(...points.map((p) => p.y)) - Math.min(...points.map((p) => p.y))
      return width / height
    }
    expect(shape(2.2)).toBeGreaterThan(shape(0.6))
  })

  it('draws weak relations longer and looser than stated ones', () => {
    const ends = [
      { size: 20, weight: 3 },
      { size: 20, weight: 3 },
    ] as const
    expect(linkDistance(...ends, 'related')).toBeGreaterThan(linkDistance(...ends, 'cites') + 50)
    expect(linkStrength(...ends, 'related')).toBeLessThan(linkStrength(...ends, 'cites'))
  })

  it('gives a heavily connected node room for its spokes and makes it hard to pull', () => {
    const hub = { size: 40, weight: 36 }
    const leaf = { size: 16, weight: 1 }
    const pair = [
      { size: 16, weight: 2 },
      { size: 16, weight: 2 },
    ] as const
    expect(linkDistance(hub, leaf, 'cites')).toBeGreaterThan(linkDistance(...pair, 'cites') + 20)
    // 弹簧强度随较小一端的连接数递减，叶子随枢纽走，而不是反过来
    expect(linkStrength(hub, leaf, 'cites')).toBeGreaterThan(linkStrength(hub, hub, 'cites'))
    expect(charge(hub)).toBeLessThan(charge(leaf))
  })

  it('keeps existing nodes in place when the graph grows and puts a new one beside its neighbour', () => {
    const { layout } = layoutWithoutMotion()
    layout.update([node('a'), node('b')], [link('e1', 'a', 'b')])
    const before = layout.positions()

    // 动画模式下更新只加热模拟、不立刻移动：新节点出现在邻居旁边，已有节点原地不动
    const live = new ForceLayout(() => undefined, true)
    live.update([node('a'), node('b')], [link('e1', 'a', 'b')])
    live.stop()
    const anchor = live.positions().get('a')!
    live.update([node('a'), node('b'), node('c')], [link('e1', 'a', 'b'), link('e2', 'c', 'a')])
    live.stop()
    const grown = live.positions()
    expect(grown.get('a')).toEqual(anchor)
    expect(distance(grown.get('c')!, anchor)).toBeLessThan(60)
    expect(before.size).toBe(2)
  })

  it('drops nodes that are no longer in the graph', () => {
    const { layout } = layoutWithoutMotion()
    layout.update([node('a'), node('b')], [link('e', 'a', 'b')])
    layout.update([node('a')], [])
    expect([...layout.positions().keys()]).toEqual(['a'])
  })

  it('reheats the simulation when a node is let go, so it springs back', () => {
    const live = new ForceLayout(() => undefined, true)
    live.update([node('a'), node('b'), node('c')], [link('e1', 'a', 'b'), link('e2', 'b', 'c')])
    live.stop()
    live.grab('b', { x: 500, y: 400 })
    live.drag('b', { x: 520, y: 410 })
    live.release('b')
    expect(live.alpha()).toBeGreaterThanOrEqual(0.3)
    live.stop()
  })

  it('does not run physics when motion is reduced: a drag just moves the node', () => {
    const { layout, positions } = layoutWithoutMotion()
    layout.update([node('a'), node('b')], [link('e', 'a', 'b')])
    layout.grab('a', { x: 10, y: 10 })
    layout.drag('a', { x: 300, y: -200 })
    layout.release('a')
    expect(positions().get('a')).toEqual({ x: 300, y: -200 })
  })
})

// cytoscape-fcose 没有自带类型声明；它是一个 cytoscape 扩展，只需交给 cytoscape.use。
declare module 'cytoscape-fcose' {
  import type cytoscape from 'cytoscape'

  const fcose: (cy: typeof cytoscape) => void
  export default fcose
}

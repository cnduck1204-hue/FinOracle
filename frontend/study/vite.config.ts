import { defineConfig } from 'vitest/config'
import { resolve } from 'node:path'
const root = import.meta.dirname
export default defineConfig({
  root,
  publicDir: resolve(root, '../public'),
  envDir: false,
  resolve: {
    alias: [{ find: /^\.\.\/auth\/AuthProvider$/, replacement: resolve(root, 'local.ts') }],
  },
  preview: { host: '127.0.0.1', port: 4197, strictPort: true },
  test: { include: ['*.test.tsx'], environment: 'node', cache: false },
})

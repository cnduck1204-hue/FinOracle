import { test, expect, type Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

// 真实栈上的关系图：数据不由用例预置，用例按库里实际有的东西断言；
// 唯一会写入的是用例自己创建、结束时删除的一条手工关系。
const backend = process.env.E2E_API_URL || 'http://127.0.0.1:8001/api/v1'
const prefix = `e2e_${randomUUID().replaceAll('-', '').slice(0, 8)}`
const names: string[] = []
const password = 'FinOracle123'
let admin: { id: string; username: string }
let user: { username: string }
let access: string
const name = () => {
  const value = prefix + (names.length + 1).toString(16).padStart(8, '0')
  names.push(value)
  return value
}
function helper(script: string, input?: string) {
  return execFileSync(
    'uv',
    [
      '--directory',
      fileURLToPath(new URL('../../backend', import.meta.url)),
      'run',
      '--locked',
      'python',
      fileURLToPath(new URL(script, import.meta.url)),
      ...(input ? [] : names),
    ],
    { input, encoding: 'utf8', timeout: 20_000 },
  )
}
async function signIn(page: Page, username: string) {
  await page.getByLabel('用户名或邮箱', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '进入工作台', exact: true }).click()
  await expect(page.getByRole('link', { name: '打开我的账号', exact: true })).toBeVisible()
}
const auth = () => ({ Authorization: `Bearer ${access}` })

test.beforeAll(async ({ request }) => {
  admin = JSON.parse(helper('./create_admin.py', JSON.stringify({ username: name(), password })))
  const login = await request.post(`${backend}/auth/login`, {
    data: { identifier: admin.username, password },
  })
  expect(login.status()).toBe(200)
  access = (await login.json()).access_token
  const username = name()
  const registered = await request.post(`${backend}/auth/register`, {
    data: { username, email: `${username}@example.com`, password, confirm_password: password },
  })
  expect(registered.status()).toBe(201)
  user = { username }
})
test.afterAll(() => {
  if (names.length) helper('./cleanup.py')
})

test('ordinary users cannot open relation review or call its endpoints', async ({ page }) => {
  const adminRequests: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/v1/admin/graph')) adminRequests.push(request.url())
  })
  await page.goto('/admin/graph')
  await signIn(page, user.username)
  await expect(page.getByRole('heading', { name: '没有访问权限' })).toBeVisible()
  await expect(page.getByRole('link', { name: '关系复核', exact: true })).toHaveCount(0)
  expect(adminRequests).toEqual([])
})

test('the graph page shows the whole library with a table equivalent and type toggles', async ({
  page,
  request,
}) => {
  const overview = await (
    await request.get(`${backend}/graph/overview`, { headers: auth() })
  ).json()

  await page.goto('/graph')
  await signIn(page, user.username)
  await expect(page.getByRole('heading', { name: '制度关系图谱', exact: true })).toBeVisible()

  if (overview.edges.length === 0) {
    await expect(page.getByRole('heading', { name: /没有识别到制度之间的关系/ })).toBeVisible()
    return
  }
  await expect(page.getByText(/\d+ 部制度 · \d+ 条关系/)).toBeVisible()
  await expect(page.getByRole('img', { name: /制度关系图：\d+ 部制度/ })).toBeVisible()

  // 与图等价的关系列表
  await page.getByText(/关系列表（\d+ 条）/).click()
  await expect(page.getByRole('table')).toBeVisible()
  expect(await page.locator('.kg-table tbody tr').count()).toBeGreaterThan(0)

  // 图例同时是类型开关：关掉再打开
  const toggle = page.locator('.kg-legend-item').first()
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', 'false')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')

  // 条文引用、但库里没有的制度单独列出
  if (overview.nodes.some((node: { kind: string }) => node.kind === 'external')) {
    await expect(page.getByRole('heading', { name: '条文引用、但制度库没有的制度' })).toBeVisible()
  }
})

test('the library switches between the list and the relation graph', async ({ page }) => {
  await page.goto('/library')
  await signIn(page, user.username)
  const graphTab = page.getByRole('tab', { name: '关系图', exact: true })
  const listTab = page.getByRole('tab', { name: '列表', exact: true })
  await expect(listTab).toHaveAttribute('aria-selected', 'true')

  await graphTab.click()
  await expect(page).toHaveURL(/layout=graph/)
  await expect(graphTab).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('region', { name: '制度关系图' })).toBeVisible()

  await listTab.click()
  await expect(page).not.toHaveURL(/layout=graph/)
  await expect(listTab).toHaveAttribute('aria-selected', 'true')
})

test('an administrator can add, reject, restore and delete a relation by hand', async ({
  page,
  request,
}) => {
  const library = await (
    await request.get(`${backend}/library?page_size=12`, { headers: auth() })
  ).json()
  const documents: { id: string; title: string }[] = library.items
  test.skip(documents.length < 2, '制度库里至少要有两部已发布制度')

  // 找一对还没有任何关系的制度，手工添加不会和自动识别的关系冲突
  let created: { id: number; source: { title: string }; target_title: string } | undefined
  outer: for (const source of documents) {
    for (const target of documents) {
      if (source.id === target.id) continue
      const response = await request.post(`${backend}/admin/graph/relations`, {
        headers: auth(),
        data: {
          source_document_id: source.id,
          target_document_id: target.id,
          relation_type: 'amends',
        },
      })
      if (response.status() === 201) {
        const candidate = await response.json()
        // 页面按对方名称搜索、每页 20 条：名称被很多关系提到时新关系可能在后面几页，换一对
        const found = await request.get(`${backend}/admin/graph/relations`, {
          headers: auth(),
          params: { q: candidate.target_title, page_size: 1 },
        })
        if ((await found.json()).total <= 18) {
          created = candidate
          break outer
        }
        const removed = await request.delete(`${backend}/admin/graph/relations/${candidate.id}`, {
          headers: auth(),
        })
        expect(removed.status()).toBe(204)
        continue
      }
      expect([409, 422]).toContain(response.status())
    }
  }
  test.skip(!created, '没有找到可以手工添加关系的制度对')
  const relation = created!

  try {
    await page.goto('/admin/graph')
    await signIn(page, admin.username)
    await expect(page.getByRole('heading', { name: '关系复核', exact: true })).toBeVisible()
    await expect(page.getByRole('group', { name: '按复核情况筛选' })).toBeVisible()

    await page.getByLabel('制度名称', { exact: true }).fill(relation.target_title)
    await page.getByRole('button', { name: '查询', exact: true }).click()
    const row = page
      .locator('.kg-review-row')
      .filter({ hasText: '手工添加' })
      .filter({ hasText: relation.source.title })
      .first()
    await expect(row).toBeVisible()
    await expect(row.getByText('已确认', { exact: true })).toBeVisible()

    // 驳回：用户立即看不到这条关系
    await row.getByRole('button', { name: '驳回', exact: true }).click()
    await expect(page.getByText('已驳回，用户不再看到这条关系。')).toBeVisible()
    expect((await request.get(`${backend}/graph/edges/${relation.id}`)).status()).toBe(401)
    expect(
      (await request.get(`${backend}/graph/edges/${relation.id}`, { headers: auth() })).status(),
    ).toBe(404)

    // 恢复后重新可见
    await row.getByRole('button', { name: '恢复待复核', exact: true }).click()
    await expect(page.getByText('已恢复为待复核。')).toBeVisible()
    expect(
      (await request.get(`${backend}/graph/edges/${relation.id}`, { headers: auth() })).status(),
    ).toBe(200)
  } finally {
    const removed = await request.delete(`${backend}/admin/graph/relations/${relation.id}`, {
      headers: auth(),
    })
    expect(removed.status()).toBe(204)
  }
})

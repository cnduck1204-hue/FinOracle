import { test, expect, type Page, type APIRequestContext } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const users: string[] = []
const password = 'FinOracle123'
const username = () => {
  const name = `e2e_${randomUUID().replaceAll('-', '').slice(0, 16)}`
  users.push(name)
  return name
}
const backend = process.env.E2E_API_URL || 'http://127.0.0.1:8001/api/v1'

async function seed(request: APIRequestContext) {
  const name = username()
  const response = await request.post(`${backend}/auth/register`, {
    data: { username: name, email: `${name}@example.com`, password, confirm_password: password },
  })
  expect(response.status()).toBe(201)
  return name
}
async function login(page: Page, name: string, destination = 'chat') {
  const dialog = page.getByRole('dialog', { name: '欢迎回来。' })
  await dialog.getByLabel('用户名或邮箱', { exact: true }).fill(name)
  await dialog.getByLabel('密码', { exact: true }).fill(password)
  await dialog.getByRole('button', { name: '进入工作台', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('link', { name: '打开我的账号', exact: true })).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/${destination}$`))
}

test.afterAll(() => {
  if (!users.length) return
  execFileSync(
    'uv',
    [
      '--directory',
      fileURLToPath(new URL('../../backend', import.meta.url)),
      'run',
      '--locked',
      'python',
      fileURLToPath(new URL('./cleanup.py', import.meta.url)),
      ...users,
    ],
    { stdio: 'pipe', timeout: 20_000 },
  )
})

test('a guest can start typing on the home page and sign in without losing the question', async ({
  page,
  request,
}) => {
  const name = await seed(request)
  const protectedRequests: string[] = []
  page.on('request', (entry) => {
    if (/\/api\/v1\/(chat|search|admin)(\/|\?|$)/.test(entry.url()))
      protectedRequests.push(entry.url())
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: /查制度，\s*核出处/ })).toBeVisible()
  const dialog = page.getByRole('dialog', { name: '欢迎回来。' })
  await expect(dialog).toHaveCount(0)
  for (const name of ['全文检索', '查看全部']) {
    await page.getByRole('link', { name, exact: true }).click()
    await expect(dialog).toBeVisible()
    await expect(page).toHaveURL(/\/chat$/)
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
  }
  const question = page.getByLabel('你想了解什么？')
  await question.fill('访客输入的制度问题')
  await question.press('Enter')
  await expect(dialog).toBeVisible()
  await expect(page).toHaveURL(/\/chat$/)
  expect(protectedRequests).toEqual([])
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(question).toHaveValue('访客输入的制度问题')
  await page.getByRole('button', { name: '发送问题' }).click()
  await expect(dialog).toBeVisible()
  await login(page, name)
  await expect(dialog).toHaveCount(0)
  await expect(question).toHaveValue('访客输入的制度问题')
  await expect(page.getByRole('button', { name: '发送问题' })).toBeEnabled()
  await page.reload()
  await expect(question).toHaveValue('访客输入的制度问题')

  const newSession = page.getByRole('button', { name: '新会话', exact: true })
  await question.fill('')
  await newSession.click()
  await question.fill('已登录时保存的新会话草稿')
  await page.getByRole('link', { name: '打开我的账号', exact: true }).click()
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await question.fill('再次登录前输入的问题')
  await question.press('Enter')
  await login(page, name)
  await expect(question).toHaveValue('再次登录前输入的问题')
  await question.fill('')
  await newSession.click()
  await expect(question).toHaveValue('已登录时保存的新会话草稿')
})

test('real registration, login, automatic draft restore, logout and sign-in again', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const name = username()
  await page.goto('/login')
  await expect(page.getByRole('heading', { name: '欢迎回来。' })).toBeVisible()
  await page.screenshot({
    path: 'test-results/preview-login.png',
    fullPage: true,
    animations: 'disabled',
  })
  await page.getByRole('button', { name: '注册账号' }).click()
  await page.getByLabel('用户名', { exact: true }).fill(name)
  await page.getByLabel('邮箱', { exact: true }).fill(`${name}@example.com`)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByLabel('确认密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '创建账号', exact: true }).click()
  await expect(page.getByText('账号已创建，请使用新账号登录。')).toBeVisible()
  await login(page, name)
  await page.getByRole('button', { name: /先厘清制度范围/ }).click()
  const question = page.getByLabel('你想了解什么？')
  await question.fill('我想梳理业务场景中的制度适用范围。')
  await expect(page.getByRole('button', { name: '保存问题草稿' })).toHaveCount(0)
  const refreshes: string[] = []
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) refreshes.push(request.url())
  })
  await page.reload()
  await expect(page).toHaveURL(/\/chat$/)
  await expect(question).toHaveValue('我想梳理业务场景中的制度适用范围。')
  expect(refreshes).toHaveLength(1)
  await page.screenshot({
    path: 'test-results/preview-workspace.png',
    fullPage: true,
    animations: 'disabled',
  })
  await page.getByRole('link', { name: '打开我的账号', exact: true }).click()
  await expect(page.getByText(`${name}@example.com`, { exact: true })).toBeVisible()
  await page.screenshot({
    path: 'test-results/preview-account.png',
    fullPage: true,
    animations: 'disabled',
  })
  await expect(page.getByRole('button', { name: /退出.*(全部|所有)/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '退出登录', exact: true })).toHaveCount(1)
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '欢迎回来。' })).toBeVisible()
  await login(page, name, 'account')
  await page.getByRole('link', { name: '打开我的账号', exact: true }).click()
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '欢迎回来。' })).toBeVisible()
  expect(errors).toEqual([])
})

test('validation and real incorrect-password response stay in the sign-in dialog', async ({
  page,
  request,
}) => {
  const name = await seed(request)
  await page.goto('/login')
  await page.getByRole('button', { name: '进入工作台' }).click()
  await expect(page.getByText('请输入用户名或邮箱，至少 3 个字符。')).toBeVisible()
  await page.getByLabel('用户名或邮箱', { exact: true }).fill(name)
  await page.getByLabel('密码', { exact: true }).fill('Wrong123')
  await page.getByRole('button', { name: '进入工作台' }).click()
  await expect(page.getByRole('alert')).toContainText('账号或密码错误')
  await expect(page).toHaveURL(/\/chat$/)
  await expect(page.getByRole('dialog', { name: '欢迎回来。' })).toBeVisible()
})

for (const mobile of [false, true]) {
  test(`profile edits persist and update navigation on ${mobile ? 'mobile' : 'desktop'}`, async ({
    page,
    request,
  }) => {
    if (mobile) await page.setViewportSize({ width: 375, height: 812 })
    const name = await seed(request)
    const updated = username()
    await page.goto('/login')
    await login(page, name)
    await page.getByRole('link', { name: '打开我的账号', exact: true }).click()
    await page.getByRole('button', { name: '编辑资料', exact: true }).click()
    await expect(page.getByLabel('用户名', { exact: true })).toHaveValue(name)
    await page.getByLabel('用户名', { exact: true }).fill(updated)
    await page.getByLabel('邮箱', { exact: true }).fill(`${updated}@example.com`)
    await page.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(page.getByRole('region', { name: '个人资料' }).getByRole('status')).toContainText(
      '个人资料已更新',
    )
    await expect(page.getByText(`${updated}@example.com`, { exact: true })).toBeVisible()
    await expect(page.locator('.sidebar-footer strong')).toHaveText(updated)
    await page.reload()
    await expect(page.getByText(`${updated}@example.com`, { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '编辑资料', exact: true }).click()
    await page.getByLabel('用户名', { exact: true }).fill('cancelled_name')
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await expect(page.getByText('cancelled_name', { exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: '编辑资料', exact: true }).click()
    await expect(page.getByLabel('用户名', { exact: true })).toHaveValue(updated)
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true)
    await page.screenshot({
      path: `test-results/preview-profile-edit-${mobile ? 'mobile' : 'desktop'}.png`,
      fullPage: true,
    })
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await page.getByRole('button', { name: '退出登录', exact: true }).click()
    await login(page, `${updated}@example.com`, 'account')
    await expect(page.getByText(`${updated}@example.com`, { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '退出登录', exact: true }).click()
  })
}

test('profile validation and duplicate errors preserve the editor and saved profile', async ({
  page,
  request,
}) => {
  const name = await seed(request)
  const taken = await seed(request)
  await page.goto('/login')
  await login(page, name)
  await page.getByRole('link', { name: '打开我的账号', exact: true }).click()
  await page.getByRole('button', { name: '编辑资料', exact: true }).click()
  await expect(page.getByRole('button', { name: '保存修改', exact: true })).toBeDisabled()
  await page.getByLabel('用户名', { exact: true }).fill('bad-name')
  await page.getByLabel('邮箱', { exact: true }).fill('bad')
  await page.getByRole('button', { name: '保存修改', exact: true }).click()
  await expect(page.getByLabel('用户名', { exact: true })).toHaveAttribute('aria-invalid', 'true')
  await expect(page.getByLabel('邮箱', { exact: true })).toHaveAttribute('aria-invalid', 'true')
  await page.getByLabel('用户名', { exact: true }).fill(taken)
  await page.getByLabel('邮箱', { exact: true }).fill(`${name}@example.com`)
  await page.getByRole('button', { name: '保存修改', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('用户名已存在')
  await page.getByLabel('用户名', { exact: true }).fill(name)
  await page.getByLabel('邮箱', { exact: true }).fill(`${taken}@example.com`)
  await page.getByRole('button', { name: '保存修改', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('邮箱已存在')
  await expect(page.locator('.sidebar-footer strong')).toHaveText(name)
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByText(`${name}@example.com`, { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
})

test('mobile layouts, navigation and account operations have no horizontal overflow', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 375, height: 812 })
  const name = await seed(request)
  await page.goto('/login')
  await expect(page.getByRole('heading', { name: '欢迎回来。' })).toBeVisible()
  await page.screenshot({
    path: 'test-results/preview-mobile-login.png',
    fullPage: true,
    animations: 'disabled',
  })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
  await login(page, name)
  await page.screenshot({
    path: 'test-results/preview-mobile-workspace.png',
    fullPage: true,
    animations: 'disabled',
  })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
  await page.getByRole('button', { name: '打开导航' }).click()
  await page.getByRole('link', { name: /制度库/ }).click()
  await expect(page.getByRole('heading', { name: '制度库', exact: true })).toBeVisible()
  await page.locator('a.mobile-account-link').click()
  await expect(page.getByText(`${name}@example.com`, { exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '欢迎回来。' })).toBeVisible()
})

test('a copied tab requests a separate login without revoking the original session', async ({
  page,
  request,
}) => {
  const name = await seed(request)
  await page.goto('/login')
  await login(page, name)
  const opened = page.waitForEvent('popup')
  await page.evaluate(() => {
    window.open('/chat', '_blank')
  })
  const copied = await opened
  await expect(copied.getByRole('heading', { name: /查制度，\s*核出处/ })).toBeVisible()
  await expect(copied.getByText('此登录正在另一个标签页使用，请在本页重新登录。')).toBeVisible()
  await copied.getByRole('link', { name: '登录', exact: true }).click()
  await expect(copied.getByRole('dialog', { name: '欢迎回来。' })).toBeVisible()
  await copied.close()
  await page.bringToFront()
  await page.reload()
  await expect(page.getByLabel('你想了解什么？')).toBeVisible()
  await page.getByRole('link', { name: '打开我的账号', exact: true }).click()
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '欢迎回来。' })).toBeVisible()
})

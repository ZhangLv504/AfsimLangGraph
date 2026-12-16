// S3-3-2 工程打包与运行目录：文件名解析、下载接口、源码面板与历史列表入口测试。
import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { createPinia } from 'pinia'
import { createServer } from 'vite'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

const vite = await createServer({
  configFile: false,
  root: fileURLToPath(new URL('..', import.meta.url)),
  plugins: [vue()],
  resolve: { alias: { '@': fileURLToPath(new URL('../src', import.meta.url)) } },
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())

const pkg = await vite.ssrLoadModule('/src/utils/runPackage.ts')
const clipboard = await vite.ssrLoadModule('/src/utils/clipboard.ts')
const { api, ApiError } = await vite.ssrLoadModule('/src/api/client.ts')
const { useScenarioStore } = await vite.ssrLoadModule('/src/stores/scenario.ts')
const { default: SourcePanel } = await vite.ssrLoadModule('/src/components/SourcePanel.vue')
const { default: HistoryPanel } = await vite.ssrLoadModule('/src/components/HistoryPanel.vue')

function sampleDetail(overrides = {}) {
  return {
    id: 7,
    run_id: 'laydown-api-1',
    title: '东海巡逻',
    chain: 'laydown',
    format: 'single',
    mode: 'laydown',
    status: 'passed',
    deliverable: true,
    behavior_layer: 'none',
    duration_sec: 120,
    platform_count: 2,
    mission_ok: true,
    is_favorite: false,
    tags: [],
    created_at: null,
    updated_at: null,
    requirement_text: '红方两架战斗机巡逻',
    run_dir: 'D:/runs/laydown-api-1',
    attempts: 1,
    laydown: null,
    manifest: null,
    platforms: [],
    checks: [],
    event_counts: {},
    ...overrides,
  }
}

test('工程包文件名清洗与 Content-Disposition 解析', () => {
  assert.equal(pkg.packageFileName('s1-batch02-s1-con-01'), 's1-batch02-s1-con-01.zip')
  assert.equal(pkg.packageFileName('蓝图/客户:雷达'), '蓝图_客户_雷达.zip')
  assert.equal(pkg.packageFileName('  '), 'scenario.zip')
  assert.equal(pkg.packageFileName('. .'), 'scenario.zip')
  assert.equal(pkg.packageFileName('foo .'), 'foo.zip')
  assert.equal(pkg.packageFileName('a.zip'), 'a.zip')
  assert.equal(
    pkg.parseDownloadFilename(
      "attachment; filename=\"scenario.zip\"; filename*=UTF-8''%E8%93%9D%E5%9B%BE.zip",
    ),
    '蓝图.zip',
  )
  assert.equal(
    pkg.parseDownloadFilename(
      "attachment; filename*=UTF-8'zh-CN'%E8%93%9D%E5%9B%BE.zip",
    ),
    '蓝图.zip',
  )
  assert.equal(
    pkg.parseDownloadFilename('attachment; xfilename="wrong.zip"; filename="right.zip"'),
    'right.zip',
  )
  assert.equal(
    pkg.parseDownloadFilename("attachment; filename*=UTF-8''%20%20; filename=\"fallback.zip\""),
    'fallback.zip',
  )
  assert.equal(pkg.parseDownloadFilename('attachment; filename="a b.zip"'), 'a b.zip')
  assert.equal(pkg.parseDownloadFilename(null), '')
  assert.equal(
    pkg.parseDownloadFilename("attachment; filename*=UTF-8''%E0%A4%A.zip; filename=fallback.zip"),
    'fallback.zip',
  )
})

test('剪贴板复制：空文本返回 false，无 document 环境不抛错，失败时清理临时节点', async (t) => {
  assert.equal(await clipboard.copyText(''), false)
  assert.equal(await clipboard.copyText('D:/runs/laydown-api-1'), false)

  const originalDoc = globalThis.document
  t.after(() => {
    if (originalDoc === undefined) delete globalThis.document
    else globalThis.document = originalDoc
  })

  let appended = false
  let removed = false
  globalThis.document = {
    body: {
      appendChild() {
        appended = true
      },
    },
    createElement() {
      return {
        value: '',
        style: {},
        setAttribute() {},
        select() {},
        setSelectionRange() {},
        remove() {
          removed = true
        },
      }
    },
    execCommand() {
      throw new Error('copy denied')
    },
  }

  assert.equal(await clipboard.copyText('D:/runs/laydown-api-1'), false)
  assert.equal(appended, true)
  assert.equal(removed, true)
})

test('工程包下载接口：请求 package 路径并解析文件名与 404 错误', async (t) => {
  const original = globalThis.fetch
  t.after(() => {
    globalThis.fetch = original
  })
  const seen = []
  globalThis.fetch = async (url) => {
    seen.push(String(url))
    return new Response(new Blob(['PK\x03\x04']), {
      status: 200,
      headers: {
        'Content-Type': 'application/zip',
        'Content-Disposition':
          "attachment; filename=\"scenario.zip\"; filename*=UTF-8''%E8%93%9D%E5%9B%BE.zip",
      },
    })
  }

  const result = await api.downloadPackage(7)
  assert.deepEqual(seen, ['/api/scenarios/7/package'])
  assert.equal(result.filename, '蓝图.zip')
  assert.equal(await result.blob.text(), 'PK\x03\x04')

  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: '运行目录没有可打包的白名单产物' }), {
      status: 404,
      headers: { 'content-type': 'application/json' },
    })
  await assert.rejects(
    () => api.downloadPackage(7),
    (error) =>
      error instanceof ApiError &&
      error.status === 404 &&
      /白名单/.test(error.message),
  )
})

test('源码面板 SSR：展示运行目录、工程包下载与复制路径入口', async () => {
  const pinia = createPinia()
  const scenario = useScenarioStore(pinia)
  scenario.current = sampleDetail()
  scenario.artifacts = [{ name: 'main.txt', size: 2048, mtime: null }]
  const app = createSSRApp(SourcePanel)
  app.use(pinia)
  const html = await renderToString(app)

  assert.match(html, /工程打包与运行目录/)
  assert.match(html, /D:\/runs\/laydown-api-1/)
  assert.match(html, /下载工程包/)
  assert.match(html, /复制运行目录路径/)
  assert.match(html, /仅打包白名单文本产物/)
  assert.match(html, /不含客户组件/)
  assert.match(html, /main\.txt/)
  assert.doesNotMatch(html, /<button[^>]*\bdisabled\b[^>]*>[\s\S]{0,200}?下载工程包/)
  assert.doesNotMatch(html, /<button[^>]*\bdisabled\b[^>]*>[\s\S]{0,200}?复制运行目录路径/)
})

test('源码面板 SSR：无运行目录时禁用下载与复制按钮', async () => {
  const pinia = createPinia()
  const scenario = useScenarioStore(pinia)
  scenario.current = sampleDetail({ run_dir: '' })
  const app = createSSRApp(SourcePanel)
  app.use(pinia)
  const html = await renderToString(app)

  assert.match(html, /（无运行目录）/)
  assert.match(html, /<button[^>]*\bdisabled\b[^>]*>[\s\S]{0,200}?下载工程包/)
  assert.match(html, /<button[^>]*\bdisabled\b[^>]*>[\s\S]{0,200}?复制运行目录路径/)
})

test('历史列表 SSR：行内提供工程包下载入口', async () => {
  const pinia = createPinia()
  const scenario = useScenarioStore(pinia)
  scenario.items = [
    {
      id: 7,
      run_id: 'laydown-api-1',
      title: '东海巡逻',
      chain: 'laydown',
      format: 'single',
      mode: 'laydown',
      status: 'passed',
      duration_sec: 120,
      platform_count: 2,
      mission_ok: true,
      is_favorite: false,
      tags: [],
      created_at: '2026-12-15T10:00:00',
      updated_at: null,
    },
  ]
  scenario.total = 1
  const app = createSSRApp(HistoryPanel)
  app.use(pinia)
  const html = await renderToString(app)

  assert.match(html, /工程包/)
  assert.match(html, /下载工程包 laydown-api-1\.zip/)
  assert.match(html, /复制为文档/)
})

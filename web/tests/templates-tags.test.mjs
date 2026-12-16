// S3-3-3 常用模板与标签检索：纯函数、新建面板模板区与历史面板标签筛选 SSR 测试。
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

const templateUtils = await vite.ssrLoadModule('/src/utils/templates.ts')
const { default: NewScenarioPanel } = await vite.ssrLoadModule(
  '/src/components/NewScenarioPanel.vue',
)
const { default: HistoryPanel } = await vite.ssrLoadModule(
  '/src/components/HistoryPanel.vue',
)
const { useTemplatesStore } = await vite.ssrLoadModule('/src/stores/templates.ts')
const { useScenarioStore } = await vite.ssrLoadModule('/src/stores/scenario.ts')
const { useCatalogStore } = await vite.ssrLoadModule('/src/stores/catalog.ts')

test('模板纯函数：旧模式/格式归并与名称清洗', () => {
  assert.equal(templateUtils.templateMode('tactic'), 'tactic')
  assert.equal(templateUtils.templateMode('standard'), 'laydown')
  assert.equal(templateUtils.templateMode('pure'), 'laydown')
  assert.equal(templateUtils.templateMode(undefined), 'laydown')
  assert.equal(templateUtils.templateFormat('blueprint'), 'blueprint')
  assert.equal(templateUtils.templateFormat('auto'), 'single')
  assert.equal(templateUtils.templateName('  东海\n 巡逻  ', 'fallback'), '东海 巡逻')
  assert.equal(templateUtils.templateName('   ', ' 需求 开头 '), '需求 开头')
  assert.equal(templateUtils.templateName('', ''), '未命名模板')
  assert.equal(templateUtils.templateName('长'.repeat(120), '').length, 80)

  const draft = templateUtils.templateDraftFromScenario({
    title: '历史方案',
    requirement_text: ' 红方 2 架战斗机巡逻；仿真 300 秒 ',
    mode: 'standard',
    format: undefined,
    chain: 'blueprint',
  })
  assert.deepEqual(draft, {
    name: '历史方案',
    requirement: '红方 2 架战斗机巡逻；仿真 300 秒',
    mode: 'laydown',
    format: 'blueprint',
  })

  const named = templateUtils.templateDraftFromScenario(
    { requirement_text: '红方 1 架战斗机', mode: 'tactic', format: 'single' },
    '  自定义 名字 ',
  )
  assert.equal(named?.name, '自定义 名字')
  assert.equal(named?.mode, 'tactic')

  const fallbackName = templateUtils.templateDraftFromScenario({
    title: '',
    requirement_text: '蓝方一架预警机在东海警戒',
  })
  assert.equal(fallbackName?.name, '蓝方一架预警机在东海警戒')
  assert.equal(
    templateUtils.templateDraftFromScenario({ requirement_text: '   ' }),
    null,
  )
})

test('新建想定面板 SSR：展示常用模板、套用/删除与保存入口', async () => {
  const pinia = createPinia()
  const app = createSSRApp(NewScenarioPanel)
  app.use(pinia)
  const templates = useTemplatesStore(pinia)
  templates.items = [
    {
      id: 'tpl-1',
      name: '东海巡逻',
      requirement: '红方 2 架战斗机在东海巡逻；仿真 300 秒',
      mode: 'laydown',
      format: 'single',
      created_at: '2026-12-16T00:00:00+00:00',
      updated_at: '2026-12-16T00:00:00+00:00',
    },
    {
      id: 'tpl-2',
      name: '协同拦截',
      requirement: '红方预警机引导战斗机拦截蓝方目标',
      mode: 'tactic',
      format: 'blueprint',
      created_at: '2026-12-16T00:00:00+00:00',
      updated_at: '2026-12-16T00:01:00+00:00',
    },
  ]
  const html = await renderToString(app)
  assert.match(html, /常用模板/)
  assert.match(html, /2 个/)
  assert.match(html, /保存为模板/)
  assert.match(html, /模板名称/)
  assert.match(html, /东海巡逻/)
  assert.match(html, /协同拦截/)
  assert.match(html, /红方预警机引导战斗机拦截蓝方目标/)
  assert.match(html, /战术行为（tactic） · 三层蓝图（blueprint）/)
  assert.match(html, /套用/)
  assert.match(html, /删除/)
})

test('新建想定面板 SSR：无模板时给出空态提示', async () => {
  const pinia = createPinia()
  const app = createSSRApp(NewScenarioPanel)
  app.use(pinia)
  const html = await renderToString(app)
  assert.match(html, /暂无模板/)
  assert.match(html, /保存为模板/)
})

function summary(overrides) {
  return {
    id: 1,
    run_id: 'laydown-api-1',
    title: '红方巡逻',
    chain: 'single',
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
    created_at: '2026-12-16T00:00:00',
    updated_at: '2026-12-16T00:00:00',
    ...overrides,
  }
}

test('历史面板 SSR：标签云、当前标签清除与行内标签展示', async () => {
  const pinia = createPinia()
  const app = createSSRApp(HistoryPanel)
  app.use(pinia)
  const catalog = useCatalogStore(pinia)
  catalog.meta = {
    chains: [],
    formats: [],
    statuses: [{ key: 'passed', label: '通过', color: '#22c55e' }],
    sides: [],
    modes: { laydown: '纯态势必达（laydown）', tactic: '战术行为（tactic）' },
    counts: {},
    asset_summary: '',
    tier3: [],
    icon_categories: [],
    side_colors: {},
    event_colors: {},
  }
  const scenario = useScenarioStore(pinia)
  scenario.items = [
    summary({ id: 1, tags: ['空战', '红方'], is_favorite: true }),
    summary({ id: 2, run_id: 'laydown-api-2', title: '预警机警戒', tags: ['空战演练'] }),
  ]
  scenario.total = 1
  scenario.tags = [
    { tag: '空战', count: 3 },
    { tag: '空战演练', count: 1 },
  ]
  scenario.filters.tag = '空战'
  const html = await renderToString(app)
  assert.match(html, /标签筛选/)
  assert.match(html, /#空战/)
  assert.match(html, /tag-count[^>]*>3</)
  assert.match(html, /#空战演练/)
  assert.match(html, /清除标签：空战/)
  assert.match(html, /取消筛选「空战」/)
  assert.match(html, /按标签「红方」筛选/)
  assert.match(html, /按标签「空战演练」筛选/)
  assert.match(html, /class="[^"]*active[^"]*tag-chip tiny-chip[^"]*"[^>]*>[\s\S]*?#空战/)
  assert.match(html, /搜索标题 \/ 需求 \/ 运行号 \/ 标签/)
})

test('历史面板 SSR：标签筛选激活但暂无标签统计时仍可清除', async () => {
  const pinia = createPinia()
  const app = createSSRApp(HistoryPanel)
  app.use(pinia)
  const scenario = useScenarioStore(pinia)
  scenario.items = []
  scenario.total = 0
  scenario.tags = []
  scenario.filters.tag = '旧标签'
  const html = await renderToString(app)
  assert.match(html, /清除标签：旧标签/)
  assert.match(html, /当前没有可选标签/)
})

test('store 联动：remove 刷新标签云、updateTags 在标签筛选下重载列表、save 同名去重', async (t) => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  t.after(() => {
    globalThis.fetch = originalFetch
    if (originalWindow === undefined) delete globalThis.window
    else globalThis.window = originalWindow
  })
  globalThis.window = { setTimeout: () => 0, clearTimeout() {} }

  const calls = []
  globalThis.fetch = async (url, init = {}) => {
    const target = String(url)
    calls.push(`${init.method || 'GET'} ${target}`)
    if (target.startsWith('/api/scenarios/1') && init.method === 'DELETE') {
      return new Response(JSON.stringify({ deleted: true, files_deleted: false }), { status: 200 })
    }
    if (target === '/api/scenarios/tags') {
      return new Response(JSON.stringify({ items: [{ tag: '蓝方', count: 1 }] }), { status: 200 })
    }
    if (target.startsWith('/api/scenarios/2') && init.method === 'PATCH') {
      return new Response(JSON.stringify(summary({ id: 2, tags: ['蓝方'] })), { status: 200 })
    }
    if (target.startsWith('/api/scenarios?')) {
      return new Response(
        JSON.stringify({ items: [summary({ id: 2, tags: ['蓝方'] })], total: 1, limit: 30, offset: 0 }),
        { status: 200 },
      )
    }
    if (target === '/api/templates' && init.method === 'POST') {
      return new Response(
        JSON.stringify({
          id: 'tpl-new',
          name: '巡逻',
          requirement: '新需求',
          mode: 'tactic',
          format: 'blueprint',
          created_at: '2026-12-16T00:00:00+00:00',
          updated_at: '2026-12-16T00:01:00+00:00',
        }),
        { status: 201 },
      )
    }
    throw new Error(`unexpected fetch: ${target}`)
  }

  const pinia = createPinia()
  const scenario = useScenarioStore(pinia)
  scenario.items = [summary({ id: 1, tags: ['空战'] }), summary({ id: 2, tags: ['空战'] })]
  scenario.total = 2
  scenario.current = {
    ...summary({ id: 2, tags: ['空战'] }),
    requirement_text: 'r',
    run_dir: '',
    attempts: 1,
    laydown: null,
    manifest: null,
    platforms: [],
    checks: [],
    event_counts: {},
  }

  await scenario.remove(1, false)
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.ok(calls.includes('GET /api/scenarios/tags'))
  assert.deepEqual(scenario.tags, [{ tag: '蓝方', count: 1 }])

  calls.length = 0
  scenario.filters.tag = '空战'
  await scenario.updateTags(['蓝方'])
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.ok(calls.some((c) => c.startsWith('GET /api/scenarios?tag=%E7%A9%BA%E6%88%98')))

  const templates = useTemplatesStore(pinia)
  templates.items = [
    {
      id: 'tpl-old',
      name: '巡逻',
      requirement: '旧需求',
      mode: 'laydown',
      format: 'single',
      created_at: '2026-12-16T00:00:00+00:00',
      updated_at: '2026-12-16T00:00:00+00:00',
    },
  ]
  await templates.save({
    name: '巡逻',
    requirement: '新需求',
    mode: 'tactic',
    format: 'blueprint',
  })
  assert.equal(templates.items.length, 1)
  assert.equal(templates.items[0].id, 'tpl-new')
})
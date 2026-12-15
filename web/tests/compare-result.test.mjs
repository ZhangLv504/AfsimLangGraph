// S3-3-1 运行结果对比：纯函数差异分类与弹窗 SSR 测试。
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

const util = await vite.ssrLoadModule('/src/utils/resultCompare.ts')
const { default: CompareResultModal } = await vite.ssrLoadModule(
  '/src/components/CompareResultModal.vue',
)

function scenario(overrides = {}) {
  return {
    id: 1,
    run_id: 'run-a',
    title: '方案 A',
    chain: 'single',
    format: 'single',
    mode: 'laydown',
    status: 'passed',
    deliverable: true,
    behavior_layer: 'none',
    duration_sec: 300,
    platform_count: 3,
    mission_ok: true,
    is_favorite: false,
    tags: ['红方'],
    created_at: null,
    updated_at: null,
    requirement_text: '红方 2 架战斗机巡逻，蓝方 1 架预警机警戒，仿真 300 秒',
    run_dir: 'workspace/runs/run-a',
    attempts: 1,
    laydown: null,
    manifest: {
      warnings: [
        { name: '默认航路', code: 'DEFAULT_ROUTE', detail: '补 50 km' },
        { name: '平台数量', code: '', detail: '需求约 3 个实例' },
      ],
      degradations: [{ code: 'CAPABILITY_APPROXIMATED', stage: 'capability', detail: '近似' }],
      mission: { ok: true, errors: [] },
    },
    platforms: [
      { name: 'red_fighter', side: 'red', role: 'fighter', count: 2 },
      { name: 'blue_awacs', side: 'blue', role: 'awacs', count: 1 },
    ],
    checks: [
      { name: '需求数量', ok: true, severity: 'error', detail: '需求 3 部署 3' },
      { name: '时间一致性', ok: true, severity: 'error', detail: '通过' },
      { name: '能力边界', ok: true, severity: 'warning', detail: '近似' },
    ],
    event_counts: {},
    ...overrides,
  }
}

test('结果对比：摘要、检查项、告警、降级与平台构成差异归类', () => {
  const left = scenario()
  const right = scenario({
    id: 2,
    run_id: 'run-b',
    title: '方案 B',
    status: 'degraded',
    deliverable: true,
    platform_count: 4,
    attempts: 2,
    requirement_text: '红方 3 架战斗机巡逻，蓝方 1 架预警机警戒，仿真 300 秒',
    manifest: {
      warnings: [
        { name: '默认航路', code: 'DEFAULT_ROUTE', detail: '补 50 km' },
        { name: '时间一致性', code: '', detail: '开火超时' },
      ],
      degradations: [
        { code: 'CAPABILITY_APPROXIMATED', stage: 'capability', detail: '近似' },
        { code: 'TIMED_EVENT_BEYOND_DURATION', stage: 'checks', detail: '超时' },
      ],
      mission: { ok: true, errors: [] },
    },
    platforms: [
      { name: 'red_fighter', side: 'red', role: 'fighter', count: 3 },
      { name: 'blue_awacs', side: 'blue', role: 'awacs', count: 1 },
    ],
    checks: [
      { name: '需求数量', ok: true, severity: 'error', detail: '需求 4 部署 4' },
      { name: '时间一致性', ok: false, severity: 'error', detail: '开火超出 60 秒' },
      {
        name: '能力边界',
        ok: false,
        severity: 'error',
        detail: '触发边界',
      },
      { name: '新增检查', ok: true, severity: 'error', detail: '通过' },
    ],
  })

  const result = util.compareScenarioResults(left, right)

  assert.equal(result.requirementChanged, true)
  const overview = Object.fromEntries(result.overview.map((row) => [row.label, row]))
  assert.equal(overview['状态'].changed, true)
  assert.equal(overview['状态'].left, 'passed')
  assert.equal(overview['状态'].right, 'degraded')
  assert.equal(overview['平台数量'].changed, true)
  assert.equal(overview['标签'].changed, false)

  const changeByName = Object.fromEntries(
    result.checks.changes.map((row) => [row.name, row]),
  )
  assert.equal(changeByName['时间一致性'].direction, 'regressed')
  assert.equal(changeByName['能力边界'].direction, 'regressed')
  assert.equal(changeByName['新增检查'].direction, 'added')
  assert.equal(result.checks.total, 4)
  assert.equal(result.checks.sameFailed.length, 0)

  assert.deepEqual(result.warnings.added, ['时间一致性'])
  assert.deepEqual(result.warnings.removed, ['平台数量'])
  assert.deepEqual(result.warnings.common, ['默认航路(DEFAULT_ROUTE)'])
  assert.deepEqual(result.degradations.added, ['TIMED_EVENT_BEYOND_DURATION'])
  assert.deepEqual(result.degradations.common, ['CAPABILITY_APPROXIMATED'])

  assert.equal(result.platforms.totalLeft, 3)
  assert.equal(result.platforms.totalRight, 4)
  assert.deepEqual(result.platforms.changes, [
    { key: 'red/fighter', side: 'red', role: 'fighter', left: 2, right: 3, delta: 1 },
  ])
})

test('结果对比：修复项、两侧共同失败与模型调用诊断', () => {
  const left = scenario({
    status: 'failed',
    deliverable: false,
    checks: [
      { name: '需求数量', ok: false, severity: 'error', detail: '少部署' },
      { name: '平台数量', ok: false, severity: 'error', detail: '多生' },
    ],
  })
  const right = scenario({
    status: 'passed',
    deliverable: true,
    checks: [
      { name: '需求数量', ok: true, severity: 'error', detail: '一致' },
      { name: '平台数量', ok: false, severity: 'error', detail: '多生' },
    ],
  })
  const diagLeft = {
    model_calls: {
      available: true,
      total_calls: 4,
      failed_calls: 1,
      total_elapsed_sec: 12.5,
      models: ['m'],
      by_stage: [],
      calls: [],
    },
  }
  const diagRight = {
    model_calls: {
      available: true,
      total_calls: 1,
      failed_calls: 0,
      total_elapsed_sec: 3.2,
      models: ['m'],
      by_stage: [],
      calls: [],
    },
  }

  const result = util.compareScenarioResults(left, right, diagLeft, diagRight)
  const changeByName = Object.fromEntries(
    result.checks.changes.map((row) => [row.name, row]),
  )
  assert.equal(changeByName['需求数量'].direction, 'fixed')
  assert.equal(result.checks.sameFailed.length, 1)
  assert.equal(result.checks.sameFailed[0].name, '平台数量')
  const overview = Object.fromEntries(result.overview.map((row) => [row.label, row]))
  assert.equal(overview['模型调用'].left, '4 次')
  assert.equal(overview['模型调用'].right, '1 次')
  assert.equal(overview['模型调用失败'].changed, true)
})

test('结果对比：同名多项检查按组聚合，不因第一条通过漏报失败与回归', () => {
  const left = scenario({
    checks: [
      { name: '通信链路', ok: true, severity: 'error', detail: '红方通信正常' },
      { name: '通信链路', ok: true, severity: 'error', detail: '蓝方通信正常' },
      { name: '平台数量', ok: true, severity: 'error', detail: '红方数量一致' },
      { name: '平台数量', ok: true, severity: 'error', detail: '蓝方数量一致' },
    ],
  })
  const right = scenario({
    id: 2,
    run_id: 'run-b',
    checks: [
      { name: '通信链路', ok: true, severity: 'error', detail: '红方通信正常' },
      { name: '通信链路', ok: false, severity: 'error', detail: '蓝方通信断链' },
      { name: '平台数量', ok: true, severity: 'error', detail: '红方数量一致' },
      { name: '平台数量', ok: false, severity: 'error', detail: '蓝方多出平台' },
    ],
  })

  const result = util.compareScenarioResults(left, right)
  const changes = Object.fromEntries(result.checks.changes.map((row) => [row.name, row]))
  assert.equal(changes['通信链路'].direction, 'regressed')
  assert.equal(changes['通信链路'].left, 'passed')
  assert.equal(changes['通信链路'].right, 'failed')
  assert.equal(changes['通信链路'].leftDetail, '红方通信正常；蓝方通信正常')
  assert.equal(changes['通信链路'].rightDetail, '蓝方通信断链')
  assert.equal(changes['平台数量'].direction, 'regressed')
  assert.equal(changes['平台数量'].rightDetail, '蓝方多出平台')
})

test('结果对比：早期拦截未运行仿真时显示未执行', () => {
  const left = scenario({
    status: 'unsupported',
    deliverable: false,
    attempts: 0,
    mission_ok: false,
    manifest: {
      warnings: [],
      degradations: [],
      fail_reason: '需求矛盾：雷达静默同时开启搜索',
      mission: { ok: false, errors: ['需求矛盾：雷达静默同时开启搜索'] },
    },
    checks: [],
    platforms: [],
  })
  const right = scenario({ id: 2, run_id: 'run-b' })

  const result = util.compareScenarioResults(left, right)
  const overview = Object.fromEntries(result.overview.map((row) => [row.label, row]))
  assert.equal(overview['仿真任务'].left, '未执行')
  assert.equal(overview['仿真任务'].right, '成功')
  assert.equal(overview['仿真任务'].changed, true)
})

test('运行结果对比弹窗可安全 SSR 渲染', async () => {
  const app = createSSRApp(CompareResultModal)
  app.use(createPinia())
  const html = await renderToString(app)
  assert.match(html, /运行结果对比/)
  assert.match(html, /方案 A/)
  assert.match(html, /方案 B/)
  assert.match(html, /只读对比两个历史方案/)
})

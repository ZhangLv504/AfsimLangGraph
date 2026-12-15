// S3-1 结果解释：纯函数分类、疑似未声明平台解析与面板 SSR 渲染测试。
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

const util = await vite.ssrLoadModule('/src/utils/resultExplanation.ts')
const { useScenarioStore } = await vite.ssrLoadModule('/src/stores/scenario.ts')
const { default: ExplanationPanel } = await vite.ssrLoadModule(
  '/src/components/ExplanationPanel.vue',
)

const SUSPECT_DETAIL =
  '需求约 23 个实例，实际部署 24 个，仍有 1 个未解释实例，可能存在多生或重复平台；疑似原文未声明：red_submarine'

function sampleDetail(overrides = {}) {
  return {
    id: 1,
    run_id: 's1-batch02-s1-lng-04',
    title: 'S1-LNG-04',
    chain: 'laydown',
    format: 'single',
    mode: 'laydown',
    status: 'passed',
    deliverable: true,
    attempts: 1,
    duration_sec: 1800,
    platform_count: 15,
    mission_ok: true,
    is_favorite: false,
    tags: [],
    created_at: null,
    updated_at: null,
    requirement_text: '红方在 30 度北 120 度东方向部署 1 个指挥控制中心……仿真 1800 秒。',
    run_dir: 'workspace/runs/s1-batch02-s1-lng-04',
    laydown: { auto_notes: ['red_sam_site 同位置单实例声明 2 次，合并为一条 count=2'] },
    manifest: {
      warnings: [
        { name: '平台数量', code: '', detail: SUSPECT_DETAIL },
        {
          name: '默认航路',
          code: 'DEFAULT_ROUTE',
          detail: 'red_fighter 单点航路，沿 54° 补 50 km',
        },
      ],
      degradations: [],
      fail_reason: '',
      mission: { ok: true, errors: [] },
    },
    platforms: [
      {
        name: 'red_submarine',
        side: 'red',
        domain: 'subsurface',
        role: 'submarine',
        model: '',
        count: 1,
      },
    ],
    checks: [
      { name: '平台数量', ok: true, severity: 'warning', detail: SUSPECT_DETAIL },
      { name: '默认航路', ok: true, severity: 'warning', detail: '...' },
      { name: '需求数量', ok: true, severity: 'error', detail: '需求数到 23 个平台，部署 24 个' },
    ],
    event_counts: {},
    ...overrides,
  }
}

test('疑似未声明平台解析：支持单/多平台、去重与尾标点', () => {
  assert.deepEqual(util.parseSuspectPlatforms(SUSPECT_DETAIL), ['red_submarine'])
  assert.deepEqual(
    util.parseSuspectPlatforms('前文；疑似原文未声明：red_awacs、blue_destroyer。后文'),
    ['red_awacs', 'blue_destroyer'],
  )
  assert.deepEqual(util.parseSuspectPlatforms('没有标记的普通告警'), [])
  assert.deepEqual(util.splitSuspectSegments(SUSPECT_DETAIL), [
    { text: '需求约 23 个实例，实际部署 24 个，仍有 1 个未解释实例，可能存在多生或重复平台；疑似原文未声明：', suspect: false },
    { text: 'red_submarine', suspect: true },
  ])
})

test('结果解释分类：疑似平台、默认补全、告警与建议各自归位', () => {
  const explanation = util.buildResultExplanation(sampleDetail())
  assert.equal(explanation.deliverable, true)
  assert.equal(explanation.defaults.length, 1)
  assert.equal(explanation.defaults[0].code, 'DEFAULT_ROUTE')
  assert.equal(explanation.warnings.length, 1)
  assert.equal(explanation.warnings[0].name, '平台数量')
  assert.deepEqual(explanation.suspects, [
    { name: 'red_submarine', side: 'red', role: 'submarine', count: 1, model: '' },
  ])
  assert.equal(explanation.autoNotes.length, 1)
  assert.equal(explanation.suggestions.length, 2)
  assert.ok(explanation.suggestions.every((item) => item.category === '修改输入'))
  assert.match(explanation.suggestions[0].text, /red_submarine/)
  assert.equal(explanation.model, null)
})

test('结果解释分类：失败原因、模型失败与仿真错误分到三类建议', () => {
  const detail = sampleDetail({
    status: 'failed',
    deliverable: false,
    manifest: {
      warnings: [],
      degradations: [],
      fail_reason: '需求矛盾：雷达静默同时开启搜索',
      mission: { ok: false, errors: ['mission.exe exited with code 1'] },
    },
    checks: [
      { name: '能力边界', ok: false, severity: 'error', detail: '超界' },
    ],
  })
  const diagnostics = {
    model_calls: {
      available: true,
      total_calls: 3,
      failed_calls: 1,
      total_elapsed_sec: 5.2,
      models: ['qwen2.5-coder-7b'],
      by_stage: [],
      calls: [],
    },
  }
  const explanation = util.buildResultExplanation(detail, diagnostics)
  assert.equal(explanation.failReason, '需求矛盾：雷达静默同时开启搜索')
  assert.deepEqual(explanation.failedChecks, [
    { name: '能力边界', detail: '超界' },
  ])
  assert.deepEqual(explanation.missionErrors, ['mission.exe exited with code 1'])
  assert.equal(explanation.model?.failedCalls, 1)
  const categories = new Set(explanation.suggestions.map((item) => item.category))
  assert.ok(categories.has('修改输入'))
  assert.ok(categories.has('检查配置'))
  assert.ok(categories.has('检查运行环境'))
})

test('结果解释面板 SSR 渲染：高亮疑似未声明平台并展示建议', async () => {
  const pinia = createPinia()
  const scenario = useScenarioStore(pinia)
  scenario.current = sampleDetail()
  const app = createSSRApp(ExplanationPanel)
  app.use(pinia)
  const html = await renderToString(app)
  assert.match(html, /疑似原文未声明（1）/)
  assert.match(html, /red_submarine/)
  assert.match(html, /平台数量告警/)
  assert.match(html, /默认航路/)
  assert.match(html, /修改输入/)
  assert.match(html, /自动处理留痕（1）/)
})

test('旧报告无 manifest.warnings 时回退 checks 中的 warning 项', () => {
  const detail = sampleDetail({ manifest: { degradations: [], mission: { ok: true, errors: [] } } })
  const explanation = util.buildResultExplanation(detail)
  assert.equal(explanation.warnings.length, 1)
  assert.equal(explanation.warnings[0].detail, SUSPECT_DETAIL)
  assert.equal(explanation.suspects[0].name, 'red_submarine')
})

test('早期拦截未运行仿真：占位 mission 不展示仿真错误，也不建议检查运行环境', () => {
  const failReason = '需求矛盾：雷达静默，同时连续开启雷达搜索'
  const detail = sampleDetail({
    status: 'unsupported',
    deliverable: false,
    attempts: 0,
    requirement_text: '雷达静默同时连续搜索',
    laydown: null,
    manifest: {
      warnings: [],
      degradations: [],
      fail_reason: failReason,
      mission: { ok: false, errors: [failReason] },
    },
    checks: [],
    platforms: [],
  })

  const explanation = util.buildResultExplanation(detail)

  assert.equal(explanation.failReason, failReason)
  assert.deepEqual(explanation.missionErrors, [])
  assert.equal(
    explanation.suggestions.some((item) => item.category === '检查运行环境'),
    false,
  )
  assert.equal(
    explanation.suggestions.filter((item) => item.text.includes(failReason)).length,
    1,
  )
})

test('多实例疑似平台定位目标取首个实例名', () => {
  assert.equal(util.suspectFocusTarget({ name: 'red_awacs', count: 2 }), 'red_awacs_1')
  assert.equal(util.suspectFocusTarget({ name: 'red_submarine', count: 1 }), 'red_submarine')
})

test('默认角色兜底归入风险与告警，不作为默认取值给出坐标建议', () => {
  const detail = sampleDetail({
    manifest: {
      warnings: [
        {
          name: '默认角色兜底',
          code: '',
          detail: 'red_airfield 角色「airfield」不在 41 种角色目录中，已按 ground 域回退默认角色 default_ground_static',
        },
      ],
      degradations: [],
      fail_reason: '',
      mission: { ok: true, errors: [] },
    },
    checks: [],
  })

  const explanation = util.buildResultExplanation(detail)

  assert.equal(explanation.defaults.length, 0)
  assert.equal(explanation.warnings.length, 1)
  assert.equal(explanation.warnings[0].name, '默认角色兜底')
  assert.equal(
    explanation.suggestions.some((item) => item.text.includes('坐标')),
    false,
  )
  assert.ok(
    explanation.suggestions.some((item) => item.text.includes('默认角色兜底')),
  )
})

test('面板 SSR 渲染：早期拦截只显示失败原因，不出现仿真错误分区文案', async () => {
  const failReason = '原文没有可部署实体依据：command_post 的角色/型号都未在需求中点名'
  const detail = sampleDetail({
    status: 'failed',
    deliverable: false,
    attempts: 0,
    laydown: null,
    manifest: {
      warnings: [],
      degradations: [],
      fail_reason: failReason,
      mission: { ok: false, errors: [failReason] },
    },
    checks: [],
    platforms: [],
  })
  const pinia = createPinia()
  const scenario = useScenarioStore(pinia)
  scenario.current = detail
  const app = createSSRApp(ExplanationPanel)
  app.use(pinia)
  const html = await renderToString(app)
  assert.match(html, /失败原因/)
  assert.doesNotMatch(html, /仿真错误/)
  assert.doesNotMatch(html, /检查 AFSIM mission\.exe/)
})

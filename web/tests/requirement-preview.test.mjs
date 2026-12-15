// S3-2 需求确认：预览卡片 SSR 渲染与新建想定面板入口测试。
import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { createPinia } from 'pinia'
import { createServer } from 'vite'
import { createSSRApp, h } from 'vue'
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

const { default: PreviewCard } = await vite.ssrLoadModule(
  '/src/components/RequirementPreviewCard.vue',
)
const { default: NewScenarioPanel } = await vite.ssrLoadModule(
  '/src/components/NewScenarioPanel.vue',
)

const SAMPLE_PREVIEW = {
  requirement: '雷达静默，同时连续开启雷达搜索，仿真 120 秒',
  units: [
    {
      side: 'red',
      side_label: '红方',
      role_key: 'fighter',
      role_label: '战斗机',
      count: 2,
      model_word: null,
      quote: '2 架战斗机',
    },
    {
      side: null,
      side_label: '阵营未明确',
      role_key: 'awacs',
      role_label: '预警机',
      count: null,
      model_word: null,
      quote: '预警机',
    },
    {
      side: 'white',
      side_label: '白方',
      role_key: 'frigate',
      role_label: '护卫舰',
      count: 1,
      model_word: null,
      quote: '1 艘护卫舰',
    },
  ],
  markers: [
    {
      severity: 'error',
      kind: 'conflict',
      code: 'REQUIREMENT_CONFLICT',
      title: '需求互斥',
      detail: '同一时段同时要求雷达静默与连续主动雷达搜索，两项要求互斥',
      quote: '雷达静默，同时连续开启雷达搜索',
    },
    {
      severity: 'info',
      kind: 'default',
      code: 'PREVIEW_DEFAULT_DURATION',
      title: '默认仿真时长',
      detail: '原文未写明仿真时长，生成时将按默认 300 秒处理',
      quote: '',
    },
  ],
  capabilities: [
    {
      status: 'approximated',
      category: 'emcon_unbounded',
      blocking: 'none',
      text: '雷达静默',
      reason: '未说明何时解除静默，只能按持续雷达静默近似',
    },
  ],
  summary: {
    unit_count: 3,
    declared_count: 3,
    side_count: 2,
    duration_sec: 120,
    duration_is_default: false,
    blocking: 'hard',
    unsupported: 0,
    approximated: 1,
    has_conflicts: true,
  },
}

async function renderCard(props) {
  const app = createSSRApp({
    render: () => h(PreviewCard, props),
  })
  return renderToString(app)
}

test('预览卡片 SSR：展示平台、需确认事项、能力边界与确认按钮', async () => {
  const html = await renderCard({ preview: SAMPLE_PREVIEW, stale: false })

  assert.match(html, /需求解析预览/)
  assert.match(html, /只读预览：不调用模型、不写运行目录/)
  assert.match(html, /预计硬拦/)
  assert.match(html, /含冲突/)
  assert.match(html, /红方/)
  assert.match(html, /战斗机/)
  assert.match(html, /×2/)
  assert.match(html, /未写数量/)
  assert.match(html, /white side/)
  assert.match(html, /白方/)
  assert.match(html, /需求互斥/)
  assert.match(html, /默认仿真时长/)
  assert.match(html, /能力边界提示/)
  assert.match(html, /近似/)
  assert.match(html, /确认并生成/)
  assert.match(html, /重新预览/)
})

test('预览卡片过期时提示并禁用确认按钮', async () => {
  const html = await renderCard({ preview: SAMPLE_PREVIEW, stale: true })
  assert.match(html, /当前预览已过期/)
  assert.match(html, /<button[^>]*disabled[^>]*>\s*确认并生成\s*<\/button>/)
})

test('新建想定面板初始 SSR：保留直接提交并提供预览入口', async () => {
  const app = createSSRApp(NewScenarioPanel)
  app.use(createPinia())
  const html = await renderToString(app)
  assert.match(html, /预览需求/)
  assert.match(html, /提交生成/)
  assert.match(html, /简单需求可直接提交生成/)
})

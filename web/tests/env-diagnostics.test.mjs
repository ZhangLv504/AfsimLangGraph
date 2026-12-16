// S2-1 环境诊断：格式化纯函数、诊断弹窗 SSR 与顶栏入口状态点 SSR 测试。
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

const envUtils = await vite.ssrLoadModule('/src/utils/envDiagnostics.ts')
const { default: EnvDiagnosticsModal } = await vite.ssrLoadModule(
  '/src/components/EnvDiagnosticsModal.vue',
)
const { default: TopBar } = await vite.ssrLoadModule('/src/components/TopBar.vue')
const { useCatalogStore } = await vite.ssrLoadModule('/src/stores/catalog.ts')

function sampleReport(status = 'fail') {
  return {
    generated_at: '2026-12-16T10:00:00+00:00',
    status,
    summary:
      status === 'fail'
        ? '环境诊断未通过：通过 5 / 提醒 1 / 失败 1（共 7 项），请先处理标红项再生成想定。'
        : '环境诊断有提醒：通过 6 / 提醒 1 / 失败 0（共 7 项），大部分功能可用，请按建议处理标黄项。',
    version: '0.1.0',
    checks: [
      {
        key: 'python',
        label: 'Python 解释器',
        status: 'ok',
        summary: 'Python 3.12.9（虚拟环境）',
        detail: '解释器：D:\\proj\\.venv\\Scripts\\python.exe；虚拟环境：D:\\proj\\.venv',
        advice: '',
        data: {},
      },
      {
        key: 'frontend',
        label: '前端构建产物',
        status: 'warn',
        summary: '前端构建产物尚未生成（web/dist/index.html 不存在）',
        detail: 'D:\\proj\\web\\dist\\index.html',
        advice: '在 web/ 目录执行 npm.cmd run build',
        data: {},
      },
      {
        key: 'models',
        label: '模型服务',
        status: 'fail',
        summary: '缺少生成模型 qwen2.5-coder-7b',
        detail: '服务模型：other-model:latest',
        advice: '执行 ollama pull qwen2.5-coder-7b',
        data: {},
      },
    ],
    config: {
      project_root: 'D:\\proj',
      python_executable: 'D:\\proj\\.venv\\Scripts\\python.exe',
      python_version: '3.12.9',
      afsim_home: 'D:\\proj\\afsim2.9en',
      afsim_bin: 'D:\\proj\\afsim2.9en\\bin',
      mission_exe: 'D:\\proj\\afsim2.9en\\bin\\mission.exe',
      ollama_host: 'http://127.0.0.1:11434',
      model_backend: 'ollama',
      llm_model: 'qwen2.5-coder-7b',
      behavior_llm_model: 'qwen2.5-coder-7b',
      embed_model: 'bge-m3',
      rag_backend: 'fts',
      corpus_root: 'D:\\proj\\afsim-tools',
      references_root: null,
      rag_dir: 'D:\\proj\\data\\rag',
      chroma_dir: 'D:\\proj\\data\\chroma',
      corpus_collection: 'afsim_corpus',
      workspace_root: 'D:\\proj\\workspace',
      runs_dir: 'D:\\proj\\workspace\\runs',
      web_dist: 'D:\\proj\\web\\dist',
      web_max_workers: 1,
      db_host: '127.0.0.1',
      db_port: 3306,
      db_name: 'afsim_bs_db',
      db_user: 'root',
      db_configured: true,
      cesium_token_configured: false,
      // 即使后端意外带上敏感键，前端白名单也不应渲染
      db_url: 'mysql+pymysql://root:LEAKED-DB-PASSWORD@127.0.0.1/afsim_bs_db',
      cesium_token: 'LEAKED-CESIUM-TOKEN',
    },
  }
}

async function renderModal(report) {
  const pinia = createPinia()
  const app = createSSRApp(EnvDiagnosticsModal)
  app.use(pinia)
  const catalog = useCatalogStore(pinia)
  catalog.envReport = report
  return renderToString(app)
}

async function renderTopBar(report, envError = '') {
  const pinia = createPinia()
  const app = createSSRApp(TopBar)
  app.use(pinia)
  const catalog = useCatalogStore(pinia)
  if (report) catalog.envReport = report
  if (envError) catalog.envError = envError
  return renderToString(app)
}

test('环境诊断工具函数：状态文案、样式与计数摘要', () => {
  assert.equal(envUtils.envStatusLabel('ok'), '通过')
  assert.equal(envUtils.envStatusLabel('warn'), '提醒')
  assert.equal(envUtils.envStatusLabel('fail'), '失败')
  assert.equal(envUtils.envStatusLabel('unknown'), '未知')
  assert.equal(envUtils.envStatusClass('fail'), 'bad')
  assert.equal(envUtils.envStatusClass('warn'), 'warn')
  assert.equal(envUtils.envStatusClass('ok'), 'ok')

  const counts = envUtils.envCheckSummary([
    { status: 'ok' },
    { status: 'ok' },
    { status: 'warn' },
    { status: 'fail' },
  ])
  assert.equal(counts.ok, 2)
  assert.equal(counts.warn, 1)
  assert.equal(counts.fail, 1)
  assert.equal(counts.total, 4)
  assert.equal(counts.text, '通过 2 · 提醒 1 · 失败 1（共 4 项）')
})

test('环境诊断工具函数：配置摘要只渲染白名单字段并格式化布尔值', () => {
  const config = {
    project_root: 'D:\\proj',
    db_configured: false,
    cesium_token_configured: true,
    references_root: null,
    db_url: 'mysql+pymysql://root:SECRET@host/db',
    cesium_token: 'SECRET-TOKEN',
    db_password: 'SECRET-PASSWORD',
  }
  const rows = envUtils.envConfigRows(config)
  const keys = rows.map((row) => row.key)
  assert.ok(keys.includes('project_root'))
  assert.ok(keys.includes('db_configured'))
  assert.ok(!keys.includes('db_url'))
  assert.ok(!keys.includes('cesium_token'))
  assert.ok(!keys.includes('db_password'))
  const byKey = Object.fromEntries(rows.map((row) => [row.key, row.value]))
  assert.equal(byKey.db_configured, '未配置')
  assert.equal(byKey.cesium_token_configured, '已配置')
  assert.equal(byKey.references_root, '未设置')
  const dumped = JSON.stringify(rows)
  assert.ok(!dumped.includes('SECRET'))
  assert.deepEqual(envUtils.envConfigRows(null), [])
})

test('环境诊断弹窗 SSR：按项展示 ok/warn/fail、建议与脱敏配置摘要', async () => {
  const html = await renderModal(sampleReport('fail'))
  assert.match(html, /环境诊断/)
  assert.match(html, /重新检测/)
  assert.match(html, /环境诊断未通过/)
  assert.match(html, /通过 1 · 提醒 1 · 失败 1（共 3 项）/)
  assert.match(html, /Python 解释器/)
  assert.match(html, /前端构建产物/)
  assert.match(html, /模型服务/)
  assert.match(html, /class="ok badge"/)
  assert.match(html, /class="warn badge"/)
  assert.match(html, /class="bad badge"/)
  assert.match(html, /check-key mono[^>]*>python</)
  assert.match(html, /check-key mono[^>]*>frontend</)
  assert.match(html, /check-key mono[^>]*>models</)
  assert.match(html, /执行 ollama pull qwen2.5-coder-7b/)
  assert.match(html, /npm\.cmd run build/)
  assert.match(html, /配置摘要（脱敏，不含数据库密码 \/ DSN 凭据 \/ Cesium Token）/)
  assert.match(html, /任务并发上限/)
  assert.match(html, /数据库凭据/)
  // 前端白名单兜底：多传的敏感键不进入渲染结果
  assert.ok(!html.includes('LEAKED-DB-PASSWORD'))
  assert.ok(!html.includes('LEAKED-CESIUM-TOKEN'))
})

test('环境诊断弹窗 SSR：加载失败时展示错误条', async () => {
  const pinia = createPinia()
  const app = createSSRApp(EnvDiagnosticsModal)
  app.use(pinia)
  const catalog = useCatalogStore(pinia)
  catalog.envError = 'Failed to fetch /api/config/diagnostics'
  const html = await renderToString(app)
  assert.match(html, /Failed to fetch \/api\/config\/diagnostics/)
  assert.match(html, /class="banner bad"/)
})

test('顶栏 SSR：warn/fail 时环境诊断入口带状态点，ok 时不带', async () => {
  const warnHtml = await renderTopBar(sampleReport('warn'))
  assert.match(warnHtml, /环境诊断/)
  assert.match(warnHtml, /class="warn diag-dot"/)
  assert.match(warnHtml, /环境诊断：存在提醒项/)

  const failHtml = await renderTopBar(sampleReport('fail'))
  assert.match(failHtml, /class="fail diag-dot"/)
  assert.match(failHtml, /环境诊断：存在失败项/)

  const okHtml = await renderTopBar({ ...sampleReport('ok'), status: 'ok' })
  assert.match(okHtml, /环境诊断/)
  assert.doesNotMatch(okHtml, /diag-dot/)
})

test('顶栏 SSR：诊断请求失败时显示红点与失败 tooltip', async () => {
  const errorHtml = await renderTopBar(null, 'Request failed: 500')
  assert.match(errorHtml, /class="fail diag-dot"/)
  assert.match(errorHtml, /环境诊断失败：Request failed: 500/)
})
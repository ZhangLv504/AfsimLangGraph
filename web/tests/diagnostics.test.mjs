// 用 Vite SSR 模块加载与纯格式化函数测试 M4.3 前端诊断与基线面板。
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

const fmt = await vite.ssrLoadModule('/src/utils/diagnosticsFormat.ts')
const { default: MetricsModal } = await vite.ssrLoadModule('/src/components/MetricsModal.vue')
const { default: ChecksPanel } = await vite.ssrLoadModule('/src/components/ChecksPanel.vue')

test('格式化函数：空样本显示无数据，四态摘要区分降级与未交付', () => {
  assert.equal(fmt.formatLatencyMs(null), '无数据')
  assert.equal(fmt.formatLatencyMs(-1), '无数据')
  assert.equal(fmt.formatLatencyMs(42.34), '42.3ms')
  assert.equal(fmt.formatLatencyMs(1250), '1.25s')
  assert.equal(fmt.formatRatioDisplay(null, 0, 0), '无数据')
  assert.equal(fmt.formatRatioDisplay(0.75, 3, 4), '75.0% (3/4)')
  assert.equal(fmt.formatStartupKind('cold'), '冷启动')
  assert.equal(fmt.formatStartupKind('warm'), '热启动')
  assert.equal(fmt.formatStartupKind('unknown'), '未知')
  assert.equal(
    fmt.formatFourState({
      execution_stage: 'done',
      result_status: 'degraded',
      deliverable: false,
      save_status: 'saved',
      summary_text: '',
    }),
    'done · 未交付 · saved',
  )
  assert.equal(
    fmt.formatModelStageLine({ stage: 'parse_laydown', calls: 2, failed: 1, elapsed_sec: 1.5 }),
    'parse_laydown: 2 次，失败 1（1.50s）',
  )
})

test('MetricsModal 与 ChecksPanel 在无数据时可安全 SSR 渲染', async () => {
  const modalHtml = await renderToString(createSSRApp(MetricsModal))
  assert.match(modalHtml, /M4\.3 本机指标基线/)

  const app = createSSRApp(ChecksPanel)
  app.use(createPinia())
  const checksHtml = await renderToString(app)
  assert.match(checksHtml, /该方案没有检查项记录/)
})

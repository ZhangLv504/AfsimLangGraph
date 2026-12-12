// 用真实 Store、SSE 解码与 Vue 面板测试终态。只替换浏览器传输，不启动服务。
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
const { useTaskStore } = await vite.ssrLoadModule('/src/stores/task.ts')
const { default: Panel } = await vite.ssrLoadModule('/src/components/NewScenarioPanel.vue')

async function setup(t, poll) {
  const app = createSSRApp(Panel)
  const pinia = createPinia()
  app.use(pinia)
  const task = useTaskStore(pinia)
  let stream
  const original = { fetch, EventSource: globalThis.EventSource, window: globalThis.window }
  t.after(() => {
    task.reset()
    Object.assign(globalThis, original)
  })
  globalThis.window = globalThis
  globalThis.EventSource = class {
    constructor() { stream = this }
    close() { this.closed = true }
    emit(event) { this.onmessage({ data: JSON.stringify(event) }) }
  }
  globalThis.fetch = async (url) => {
    if (url.endsWith('/generate')) return Response.json({ task_id: 't', run_id: 'r', stage: 'queued' })
    assert.ok(url.endsWith('/tasks/t'))
    return poll()
  }
  await task.submit({ requirement: 'test' })
  return { task, stream, html: () => renderToString(app) }
}

const done = { task_id: 't', stage: 'done', progress: 100, finished: true }

test('已保存的失败报告可查看，完成不等于可交付', async (t) => {
  const { task, stream, html } = await setup(t)
  stream.emit({ ...done, result_status: 'failed', deliverable: false,
    save_status: 'saved', db_saved: true, scenario_id: 9, message: '未交付，报告已入库' })
  assert.equal(task.scenarioId, 9)
  assert.equal(stream.closed, true)
  const panel = await html()
  assert.match(panel, /未交付，报告已入库/)
  assert.match(panel, /查看报告/)
  assert.doesNotMatch(panel, /查看方案与三维态势/)
})

test('SSE 断线后从轮询取得降级交付结果，回滚时不关联记录', async (t) => {
  const { task, stream, html } = await setup(t, () => Response.json({
    ...done, result_status: 'degraded', deliverable: true, db_saved: false,
    save_status: 'failed', scenario_id: null, message: '已降级交付，报告未入库',
  }))
  stream.onerror()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(task.running, false)
  assert.equal(task.error, '')
  assert.equal(task.resultStatus, 'degraded')
  assert.equal(task.deliverable, true)
  assert.equal(task.scenarioId, null)
  const panel = await html()
  assert.match(panel, /已降级交付，报告未入库/)
  assert.match(panel, /入库失败/)
  assert.doesNotMatch(panel, /连接中断|查看报告|查看方案与三维态势/)
})

test('旧服务没有新字段时不从固定消息推断成功', async (t) => {
  const { task, stream, html } = await setup(t)
  stream.emit({ ...done, message: '已入库，可加载三维态势', scenario_id: null })
  assert.equal(task.deliverable, null)
  assert.equal(task.scenarioId, null)
  assert.doesNotMatch(await html(), /已入库/)
})

test('执行异常没有交付结论，迟到的事件不会覆盖终态', async (t) => {
  const { task, stream, html } = await setup(t)
  stream.emit({ ...done, stage: 'error', error: '执行中断' })
  stream.emit({ ...done, scenario_id: 7, db_saved: true, save_status: 'saved' })
  assert.equal(task.scenarioId, null)
  assert.equal(task.deliverable, null)
  assert.match(await html(), /执行中断/)
})

test('已交付且成功入库时显示方案入口', async (t) => {
  const { task, stream, html } = await setup(t)
  stream.emit({ ...done, scenario_id: 12, db_saved: true, save_status: 'saved',
    result_status: 'passed', deliverable: true, message: '已交付，报告已入库' })
  assert.equal(task.scenarioId, 12)
  assert.match(await html(), /查看方案与三维态势/)
})

test('轮询返回 404 时解除提交锁，不伪造执行或交付结论', async (t) => {
  const { task, stream, html } = await setup(t, () => Response.json({}, { status: 404 }))
  stream.onerror()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(task.running, false)
  assert.equal(task.finished, false)
  assert.equal(task.deliverable, null)
  assert.match(await html(), /结果未知/)
})

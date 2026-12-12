// 使用真实 Pinia 状态和 REST 客户端，仅替换网络与确认对话框。
import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createPinia } from 'pinia'
import { createServer } from 'vite'

const vite = await createServer({
  configFile: false,
  root: fileURLToPath(new URL('..', import.meta.url)),
  resolve: { alias: { '@': fileURLToPath(new URL('../src', import.meta.url)) } },
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { useDocuments } = await vite.ssrLoadModule('/src/stores/documents.ts')

function revision(n, overrides = {}) {
  return {
    document_id: 'doc', revision_id: 'r' + n, revision_no: n,
    snapshot: { title: '初稿', description: '', tags: ['复核'], notes: '', requirement_text: '来源', ...overrides },
  }
}

function setup(t, handler, rows = [revision(1)]) {
  const store = useDocuments(createPinia())
  const original = { fetch, window: globalThis.window }
  t.after(() => Object.assign(globalThis, original))
  globalThis.window = { confirm: () => false }
  globalThis.fetch = async (url, options) => {
    const request = new URL(url, 'http://localhost')
    if (request.pathname === '/api/documents' && !options.body) return Response.json(rows)
    return handler(request, options.body && JSON.parse(options.body))
  }
  return store
}

test('空白文档保存完整字段，标签去重，草稿不写入原始需求', async t => {
  let sent
  const store = setup(t, (_, payload) => {
    sent = payload
    return Response.json(revision(1, payload.fields))
  }, [])
  await store.refresh()
  store.draft.title = '  新文档  '
  store.tag = '复核'
  store.addTag()
  store.tag = ' 复核 '
  await store.submit()
  assert.deepEqual(sent.fields, { title: '新文档', description: '', tags: ['复核'], notes: '' })
  assert.ok(sent.operation_id)
  assert.equal('base_revision_id' in sent, false)
  assert.equal(store.dirty, false)
  store.copy()
  assert.equal(store.base, null)
  assert.equal(store.dirty, true)
  assert.equal('requirement_text' in store.draft, false)
})

test('409 保留草稿，同字段需选择，合并后显式提交最新基版', async t => {
  const writes = []
  const current = revision(2, { title: '甲', description: '远端说明' })
  const store = setup(t, (_, body) => {
    writes.push(body)
    if (writes.length === 1) return Response.json({ detail: { message: '冲突', current } }, { status: 409 })
    return Response.json(revision(3, body.fields))
  })
  await store.refresh()
  store.draft.title = '乙'
  store.draft.notes = '本地内容'
  await store.submit()
  assert.equal(store.readyToMerge, false)
  assert.equal(store.draft.title, '乙')
  assert.equal(store.canSave, false)
  store.choices.title = 'mine'
  store.merge()
  assert.equal(store.draft.description, '远端说明')
  assert.equal(store.draft.notes, '本地内容')
  assert.equal(store.draft.title, '乙')
  assert.equal(writes.length, 1)
  await store.submit()
  assert.equal(writes[1].base_revision_id, 'r2')
  assert.notEqual(writes[1].operation_id, writes[0].operation_id)
  assert.equal(store.base.revision_no, 3)
})

test('服务端 503 后停用保存，重连与重试保留内容和操作号', async t => {
  const writes = []
  const store = setup(t, (_, body) => {
    writes.push(body)
    if (writes.length === 1) return Response.json({ detail: '离线' }, { status: 503 })
    return Response.json(revision(2, body.fields))
  })
  await store.refresh()
  store.draft.title = '离线草稿'
  await store.submit()
  assert.equal(store.offline, true)
  await store.submit()
  assert.equal(writes.length, 1)
  await store.refresh()
  assert.equal(store.draft.title, '离线草稿')
  await store.submit()
  assert.deepEqual(writes[0], writes[1])
  assert.equal(store.dirty, false)
})

test('误切换不会丢草稿，修改请求后使用新操作号，提交期间阻止重复保存', async t => {
  const writes = []
  const store = setup(t, (_, body) => {
    writes.push(body)
    if (writes.length === 1) throw new TypeError('连接中断')
    return Response.json(revision(2, body.fields))
  })
  await store.refresh()
  store.draft.title = '修改'
  await store.select(null)
  assert.equal(store.base.revision_id, 'r1')
  await store.submit()
  await store.refresh()
  store.draft.title = '再次修改'
  await Promise.all([store.submit(), store.submit()])
  assert.equal(writes.length, 2)
  assert.notEqual(writes[0].operation_id, writes[1].operation_id)
})

test('比较方向可切换，未保存时禁止恢复，恢复请求携带头版本和来源版本', async t => {
  const writes = []
  const store = setup(t, (url, body) => {
    if (url.pathname.endsWith('/diff')) return Response.json(Object.fromEntries(url.searchParams))
    if (url.pathname.endsWith('/revisions')) return Response.json([revision(2), revision(1)])
    writes.push(body)
    return Response.json(revision(3))
  }, [revision(2)])
  await store.refresh()
  store.draft.notes = '本地'
  await store.showHistory()
  assert.deepEqual(store.diff, { from: 'r1', to: 'r2' })
  store.from = 'r2'
  store.to = 'r1'
  await store.compare()
  assert.deepEqual(store.diff, { from: 'r2', to: 'r1' })
  await store.submit('r1')
  assert.equal(writes.length, 0)
  store.draft.notes = ''
  await store.submit('r1')
  assert.equal(writes[0].base_revision_id, 'r2')
  assert.equal(writes[0].source_revision_id, 'r1')
  assert.equal(store.base.revision_no, 3)
})

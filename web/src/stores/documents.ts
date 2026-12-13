import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { ApiError, documentApi } from '@/api/client'
import type { CopySource, DocumentFields, LinkedRun, Revision, RevisionDiff, RunOrigin, RunRef } from '@/api/types'

export const fieldLabels = {
  title: '文档标题', description: '说明', tags: '标签', notes: '备注', requirement_text: '原始需求',
}
export const editable = ['title', 'description', 'tags', 'notes'] as const
type Key = typeof editable[number]
type Choices = Partial<Record<Key, 'mine' | 'latest'>>
const pageSize = 30

function fieldsOf(row?: Revision | null): DocumentFields {
  const s = row?.snapshot
  return { title: s?.title ?? '', description: s?.description ?? '', tags: [...(s?.tags ?? [])], notes: s?.notes ?? '' }
}

function operationId(): string {
  if (crypto.randomUUID) return crypto.randomUUID()
  // 局域网 HTTP 环境不一定开放 randomUUID。
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export const useDocuments = defineStore('documents', () => {
  const heads = ref<Revision[]>([])
  const history = ref<Revision[]>([])
  const moreHeads = ref(false)
  const moreHistory = ref(false)
  const base = ref<Revision | null>(null)
  const draft = ref(fieldsOf())
  const tag = ref('')
  const requestedRun = ref<RunRef | null>(null)
  const imported = ref<{ source: CopySource; origin: RunOrigin; text: string } | null>(null)
  const origin = computed(() => base.value?.snapshot.origin ?? imported.value?.origin)
  const requirement = computed(() => base.value?.snapshot.requirement_text ?? imported.value?.text)
  const runs = ref<LinkedRun[]>([])
  const moreRuns = ref(false)
  const tab = ref<'edit' | 'history' | 'runs'>('edit')
  const from = ref('')
  const to = ref('')
  const diff = ref<RevisionDiff | null>(null)
  const busy = ref(false)
  const offline = ref(false)
  const error = ref('')
  const notice = ref('')
  const latest = ref<Revision | null>(null)
  const choices = ref<Choices>({})
  let pending: { key: string; id: string } | null = null
  let initialized = false

  const fields = computed<DocumentFields>(() => ({
    ...draft.value,
    title: draft.value.title.trim(),
    tags: [...new Set([...draft.value.tags, tag.value.trim()].filter(Boolean))],
  }))
  const dirty = computed(() => !!imported.value || tag.value.length > 0 ||
    JSON.stringify(draft.value) !== JSON.stringify(fieldsOf(base.value)))
  const invalid = computed(() => {
    if (!fields.value.title) return '请填写文档标题'
    if ([...fields.value.title].length > 200) return '标题最多 200 个字符'
    if (fields.value.tags.length > 32) return '最多添加 32 个标签'
    if (fields.value.tags.some(v => [...v].length > 64)) return '标签最多 64 个字符'
    return ''
  })
  const canSave = computed(() => !busy.value && !offline.value && !latest.value && !invalid.value &&
    JSON.stringify(fields.value) !== JSON.stringify(fieldsOf(base.value)))
  const conflicts = computed(() => {
    if (!latest.value || !base.value) return []
    const old = base.value.snapshot
    const current = latest.value.snapshot
    return editable.filter(key => JSON.stringify(current[key]) !== JSON.stringify(fields.value[key]))
      .map(key => ({
        key, mine: fields.value[key], latest: current[key],
        mineChanged: JSON.stringify(fields.value[key]) !== JSON.stringify(old[key]),
        serverChanged: JSON.stringify(current[key]) !== JSON.stringify(old[key]),
      }))
  })
  const readyToMerge = computed(() => conflicts.value.every(c =>
    !c.mineChanged || !c.serverChanged || choices.value[c.key]))

  function addTag() {
    if (!tag.value.trim() || fields.value.tags.length > 32) return
    draft.value.tags = fields.value.tags
    tag.value = ''
  }

  function load(row: Revision | null) {
    initialized = true
    base.value = row
    imported.value = null
    runs.value = []
    moreRuns.value = false
    draft.value = fieldsOf(row)
    tag.value = ''
    tab.value = 'edit'
    latest.value = null
    choices.value = {}
    history.value = []
    diff.value = null
    from.value = to.value = ''
    pending = null
    notice.value = error.value = ''
  }

  // 同一时间只允许一次取数或提交。保存时锁住输入，避免响应覆盖新编辑。
  async function run(action: () => Promise<void>) {
    if (busy.value) return
    busy.value = true
    error.value = notice.value = ''
    try {
      await action()
      offline.value = false
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        const current = (cause.detail as { current?: Revision } | null)?.current
        if (current && current.document_id === base.value?.document_id) {
          latest.value = current
          heads.value = heads.value.map(row => row.document_id === current.document_id ? current : row)
          choices.value = {}
          tab.value = 'edit'
          pending = null
          return
        }
      }
      if (cause instanceof ApiError && cause.status === 422) {
        error.value = '请检查标题、标签及文本长度，修改后再保存。'
      } else if (!(cause instanceof ApiError) || cause.status >= 500) {
        offline.value = true
        error.value = '文档服务不可用。草稿保留在本页，请重新连接后再试。'
      } else {
        error.value = cause.message
      }
    } finally {
      busy.value = false
    }
  }

  async function refresh(append = false) {
    await run(async () => {
      const rows = await documentApi.list(append ? heads.value.length : 0, pageSize)
      const all = append ? heads.value.concat(rows) : rows
      heads.value = [...new Map(all.map(row => [row.document_id, row])).values()]
      moreHeads.value = rows.length === pageSize
      if (!initialized && !dirty.value) load(rows[0] ?? null)
      else if (!append && base.value && !dirty.value && !latest.value && !pending && tab.value === 'edit') {
        load(await documentApi.head(base.value.document_id))
      }
    })
  }

  async function select(id: string | null) {
    if (busy.value) return
    if (dirty.value && !window.confirm('切换会放弃本页未保存的内容，确定继续吗？')) return
    if (id === null) load(null)
    else await run(async () => load(await documentApi.head(id)))
  }

  async function preview(item: RunRef) {
    if (busy.value) return
    await run(async () => {
      const [data, rows] = await Promise.all([
        documentApi.preview(item.scenario_id), documentApi.list(0, pageSize),
      ])
      heads.value = rows
      moreHeads.value = rows.length === pageSize
      if (data.run_id !== item.run_id || data.scenario_id !== item.scenario_id) {
        error.value = '历史索引已变化，请刷新历史方案后重试。'
        return
      }
      if (data.blocked_reason || !data.origin || !data.requirement_text) {
        error.value = item.run_id + ' 仅可在历史方案中查看。' + (data.blocked_reason || '来源不完整')
        return
      }
      if (dirty.value && !window.confirm('复制会放弃本页未保存的内容，确定继续吗？')) return
      load(null)
      imported.value = { source: data.origin, origin: data.origin, text: data.requirement_text }
      draft.value = { ...fieldsOf(), title: data.title, tags: [...data.tags] }
    })
  }

  async function showRuns(append = false) {
    const row = base.value
    if (!row || latest.value) return
    await run(async () => {
      const rows = await documentApi.runs(row.document_id, append ? runs.value.length : 0, pageSize)
      const all = append ? runs.value.concat(rows) : rows
      runs.value = [...new Map(all.map(r => [r.run_id, r])).values()]
      moreRuns.value = rows.length === pageSize
      tab.value = 'runs'
    })
  }

  async function link(item: RunRef) {
    const row = base.value
    if (!row || !requirement.value || dirty.value || latest.value || offline.value || busy.value) return
    if (!window.confirm('将 ' + item.run_id + ' 关联到 V' + row.revision_no + '？关联后不可转移。')) return
    await run(async () => {
      const saved = await documentApi.link(row, item)
      runs.value = [saved, ...runs.value.filter(r => r.run_id !== saved.run_id)]
      notice.value = '已关联到 V' + saved.revision_no
    })
  }

  async function compare() {
    const row = base.value
    diff.value = null
    if (!row || !from.value || !to.value) return
    diff.value = await documentApi.compare(row.document_id, from.value, to.value)
  }

  async function showHistory(append = false) {
    const row = base.value
    if (!row || busy.value || latest.value) return
    await run(async () => {
      const rows = await documentApi.history(row.document_id, append ? history.value.length : 0, pageSize)
      const all = append ? history.value.concat(rows) : rows
      history.value = [...new Map(all.map(r => [r.revision_id, r])).values()]
      moreHistory.value = rows.length === pageSize
      tab.value = 'history'
      if (!append) {
        from.value = (rows[1] ?? rows[0])?.revision_id ?? ''
        to.value = rows[0]?.revision_id ?? ''
        await compare()
      }
    })
  }

  async function submit(source?: string) {
    if (busy.value || offline.value || latest.value) return
    const row = base.value
    if (source) {
      if (!row || dirty.value || source === row.revision_id) return
    } else if (!canSave.value) return
    const payload = fields.value
    const copySource = imported.value?.source
    const key = JSON.stringify([row?.revision_id, source, copySource, source ? null : payload])
    if (pending?.key !== key) pending = { key, id: operationId() }
    const id = pending.id
    await run(async () => {
      const saved = source && row
        ? await documentApi.restore(id, row, source)
        : await documentApi.save(id, payload, row, copySource)
      load(saved)
      heads.value = [saved, ...heads.value.filter(r => r.document_id !== saved.document_id)]
      notice.value = (source ? '已恢复为新版本' : '已保存') + ' V' + saved.revision_no
    })
  }

  function merge() {
    if (!latest.value || !readyToMerge.value) return
    const merged = fieldsOf(latest.value)
    for (const c of conflicts.value) {
      if (c.mineChanged && (!c.serverChanged || choices.value[c.key] === 'mine')) {
        Object.assign(merged, { [c.key]: c.mine })
      }
    }
    load(latest.value)
    draft.value = merged
    notice.value = '已载入最新版本。'
  }

  function copy() {
    const local = fields.value
    const row = base.value
    load(null)
    if (row?.snapshot.origin && row.snapshot.requirement_text) {
      imported.value = {
        source: { document_id: row.document_id, revision_id: row.revision_id },
        origin: row.snapshot.origin, text: row.snapshot.requirement_text,
      }
    }
    draft.value = local
  }

  return {
    requestedRun, origin, requirement, runs, moreRuns, preview, showRuns, link,
    heads, history, moreHeads, moreHistory, base, draft, tag, tab, from, to, diff, busy,
    offline, error, notice, latest, choices, dirty, invalid, canSave, conflicts, readyToMerge,
    addTag, refresh, select, showHistory, compare: () => run(compare), submit, merge, copy,
  }
})

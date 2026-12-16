// 方案数据状态：列表筛选、详情、产物原文与本地同步。
// 三维加载由 scene store 负责，这里只管 REST 数据。

import { defineStore } from 'pinia'
import { computed, reactive, ref } from 'vue'
import { api } from '@/api/client'
import type {
  Artifact,
  EventItem,
  ScenarioDetail,
  ScenarioSummary,
  ScenarioTag,
  SyncResult,
} from '@/api/types'

export const useScenarioStore = defineStore('scenario', () => {
  const items = ref<ScenarioSummary[]>([])
  const total = ref(0)
  const tags = ref<ScenarioTag[]>([])
  const filters = reactive({
    status: '',
    chain: '',
    mode: '',
    format: '',
    side: '',
    keyword: '',
    tag: '',
    favoriteOnly: false,
    limit: 30,
    offset: 0,
  })

  const current = ref<ScenarioDetail | null>(null)
  const selectedId = ref<number | null>(null)
  const artifacts = ref<Artifact[]>([])
  // 时间轴刻度用：一次取 500 条足够覆盖单次想定的关键事件
  const events = ref<EventItem[]>([])
  const sourceName = ref('')
  const sourceText = ref('')

  const loadingList = ref(false)
  const loadingDetail = ref(false)
  const syncing = ref(false)
  const error = ref('')
  const notice = ref('')

  const hasMore = computed(() => items.value.length < total.value)

  function fail(cause: unknown): void {
    error.value = cause instanceof Error ? cause.message : String(cause)
  }

  function flash(text: string): void {
    notice.value = text
    window.setTimeout(() => {
      if (notice.value === text) notice.value = ''
    }, 4000)
  }

  async function loadList(reset = true): Promise<void> {
    if (reset) filters.offset = 0
    loadingList.value = true
    try {
      const page = await api.listScenarios({
        status: filters.status || undefined,
        chain: filters.chain || undefined,
        mode: filters.mode || undefined,
        format: filters.format || undefined,
        side: filters.side || undefined,
        keyword: filters.keyword || undefined,
        tag: filters.tag || undefined,
        favorite_only: filters.favoriteOnly || undefined,
        limit: filters.limit,
        offset: filters.offset,
      })
      items.value = reset ? page.items : [...items.value, ...page.items]
      total.value = page.total
      error.value = ''
      if (reset) void loadTags()
    } catch (cause) {
      fail(cause)
    } finally {
      loadingList.value = false
    }
  }

  // 常用标签统计：失败不阻断方案列表（例如旧库/断库时列表本身也会单独报错）
  async function loadTags(): Promise<void> {
    try {
      tags.value = (await api.listScenarioTags()).items
    } catch {
      tags.value = []
    }
  }

  async function loadMore(): Promise<void> {
    if (!hasMore.value || loadingList.value) return
    filters.offset = items.value.length
    await loadList(false)
  }

  async function select(id: number): Promise<ScenarioDetail | null> {
    loadingDetail.value = true
    try {
      const detail = await api.getScenario(id)
      current.value = detail
      selectedId.value = id
      error.value = ''
      artifacts.value = await api.artifacts(id).catch(() => [])
      events.value = await api
        .events(id, { limit: 500 })
        .then((page) => page.items)
        .catch(() => [])
      sourceName.value = ''
      sourceText.value = ''
      return detail
    } catch (cause) {
      fail(cause)
      return null
    } finally {
      loadingDetail.value = false
    }
  }

  async function refreshCurrent(): Promise<void> {
    if (selectedId.value === null) return
    await select(selectedId.value)
  }

  async function toggleFavorite(target?: ScenarioSummary): Promise<void> {
    const scenario = target ?? current.value
    if (!scenario) return
    try {
      const updated = await api.patchScenario(scenario.id, {
        is_favorite: !scenario.is_favorite,
      })
      if (current.value && current.value.id === updated.id) current.value.is_favorite = updated.is_favorite
      const row = items.value.find((item) => item.id === updated.id)
      if (row) row.is_favorite = updated.is_favorite
    } catch (cause) {
      fail(cause)
    }
  }

  async function rename(title: string): Promise<void> {
    if (!current.value) return
    try {
      const updated = await api.patchScenario(current.value.id, { title })
      current.value.title = updated.title
      const row = items.value.find((item) => item.id === updated.id)
      if (row) row.title = updated.title
      flash('标题已更新')
    } catch (cause) {
      fail(cause)
    }
  }

  async function updateTags(tags: string[]): Promise<void> {
    if (!current.value) return
    try {
      const updated = await api.patchScenario(current.value.id, {
        tags: tags.join(','),
      })
      current.value.tags = updated.tags
      const row = items.value.find((item) => item.id === updated.id)
      if (row) row.tags = updated.tags
      if (filters.tag) void loadList()
      else void loadTags()
      flash('标签已更新')
    } catch (cause) {
      fail(cause)
    }
  }

  async function remove(id: number, deleteFiles = false): Promise<void> {
    try {
      await api.deleteScenario(id, deleteFiles)
      items.value = items.value.filter((item) => item.id !== id)
      total.value = Math.max(0, total.value - 1)
      if (current.value?.id === id) {
        current.value = null
        selectedId.value = null
        events.value = []
        artifacts.value = []
        sourceName.value = ''
        sourceText.value = ''
      }
      void loadTags()
      flash(deleteFiles ? '已删除记录与磁盘产物' : '已删除记录（产物保留）')
    } catch (cause) {
      fail(cause)
    }
  }

  async function sync(): Promise<SyncResult | null> {
    syncing.value = true
    try {
      const result = await api.syncWorkspace({ limit: 300 })
      flash(
        `同步完成：新增 ${result.imported}，跳过 ${result.skipped}，失败 ${result.failed}`,
      )
      await loadList()
      return result
    } catch (cause) {
      fail(cause)
      return null
    } finally {
      syncing.value = false
    }
  }

  async function openArtifact(name: string): Promise<void> {
    if (!current.value) return
    try {
      sourceText.value = await api.artifactText(current.value.id, name)
      sourceName.value = name
    } catch (cause) {
      fail(cause)
    }
  }

  return {
    items,
    total,
    tags,
    filters,
    current,
    selectedId,
    artifacts,
    events,
    sourceName,
    sourceText,
    loadingList,
    loadingDetail,
    syncing,
    error,
    notice,
    hasMore,
    loadList,
    loadTags,
    loadMore,
    select,
    refreshCurrent,
    toggleFavorite,
    rename,
    updateTags,
    remove,
    sync,
    openArtifact,
  }
})

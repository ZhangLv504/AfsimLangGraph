<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { ScenarioSummary } from '@/api/types'
import { useCatalogStore } from '@/stores/catalog'
import { useDocuments } from '@/stores/documents'
import { useScenarioStore } from '@/stores/scenario'
import { useUiStore } from '@/stores/ui'
import { packageFileName, saveBlob } from '@/utils/runPackage'

const catalog = useCatalogStore()
const docs = useDocuments()
const scenario = useScenarioStore()
const ui = useUiStore()

const keyword = ref(scenario.filters.keyword)
const packagingId = ref<number | null>(null)
let debounce = 0

watch(keyword, (value) => {
  window.clearTimeout(debounce)
  debounce = window.setTimeout(() => {
    scenario.filters.keyword = value
    scenario.loadList()
  }, 260)
})

watch(
  () => [
    scenario.filters.status,
    scenario.filters.mode,
    scenario.filters.format,
    scenario.filters.favoriteOnly,
    scenario.filters.tag,
  ],
  () => scenario.loadList(),
)

function toggleTag(tag: string): void {
  scenario.filters.tag = scenario.filters.tag === tag ? '' : tag
}

function filterByTag(tag: string): void {
  scenario.filters.tag = tag
}

function clearTag(): void {
  scenario.filters.tag = ''
}

onMounted(async () => {
  if (!catalog.meta) await catalog.load()
})

async function open(id: number): Promise<void> {
  ui.rightTab = 'detail'
  ui.rightOpen = true
  await scenario.select(id)
}

function formatTime(value: string | null): string {
  if (!value) return ''
  return value.replace('T', ' ').slice(0, 16)
}

async function remove(id: number, runId: string): Promise<void> {
  if (!window.confirm(`删除记录 ${runId}？磁盘产物会保留。`)) return
  await scenario.remove(id, false)
}

async function downloadPackage(item: ScenarioSummary): Promise<void> {
  if (packagingId.value !== null) return
  packagingId.value = item.id
  try {
    const { blob, filename } = await api.downloadPackage(item.id)
    const targetName = packageFileName(filename || item.run_id)
    saveBlob(blob, targetName)
    ui.notify(`工程包已开始下载：${targetName}`)
  } catch (cause) {
    ui.notify(cause instanceof Error ? cause.message : String(cause), 'error')
  } finally {
    packagingId.value = null
  }
}
</script>

<template>
  <div class="panel">
    <div class="filters">
      <input v-model="keyword" class="input" placeholder="搜索标题 / 需求 / 运行号 / 标签" />
      <div class="filter-row">
        <select v-model="scenario.filters.status" class="select">
          <option value="">全部状态</option>
          <option v-for="item in catalog.statusOptions" :key="item.key" :value="item.key">
            {{ item.label }}
          </option>
        </select>
        <label class="fav-toggle">
          <input v-model="scenario.filters.favoriteOnly" type="checkbox" />
          仅收藏
        </label>
      </div>
      <div class="filter-row-dual">
        <select v-model="scenario.filters.mode" class="select">
          <option value="">全部模式</option>
          <option value="laydown">纯态势必达（laydown）</option>
          <option value="tactic">战术行为（tactic）</option>
          <option value="standard">标准（历史）</option>
          <option value="pure">纯净（历史）</option>
          <option value="legacy">兜底（历史）</option>
        </select>
        <select v-model="scenario.filters.format" class="select">
          <option value="">全部格式</option>
          <option value="single">单文件（single）</option>
          <option value="blueprint">三层蓝图（blueprint）</option>
        </select>
      </div>
      <div v-if="scenario.tags.length || scenario.filters.tag" class="tag-filter">
        <div class="tag-filter-head">
          <span class="muted">标签筛选</span>
          <button
            v-if="scenario.filters.tag"
            class="btn btn-ghost tiny clear-tag"
            @click="clearTag"
          >
            清除标签：{{ scenario.filters.tag }} ✕
          </button>
        </div>
        <div v-if="scenario.tags.length" class="tag-cloud">
          <button
            v-for="item in scenario.tags"
            :key="item.tag"
            class="chip tag-chip"
            :class="{ active: scenario.filters.tag === item.tag }"
            :title="`筛选标签「${item.tag}」`"
            @click="toggleTag(item.tag)"
          >
            #{{ item.tag }}<span class="tag-count">{{ item.count }}</span>
          </button>
        </div>
        <p v-else class="muted tag-empty">当前没有可选标签</p>
      </div>
    </div>

    <div class="summary muted">
      共 {{ scenario.total }} 条 · 已加载 {{ scenario.items.length }} 条
    </div>

    <ul class="list">
      <li
        v-for="item in scenario.items"
        :key="item.id"
        class="row"
        :class="{ active: scenario.selectedId === item.id }"
        @click="open(item.id)"
      >
        <div class="row-head">
          <span class="dot" :style="{ background: catalog.statusColor(item.status) }"></span>
          <span class="title">{{ item.title || item.run_id }}</span>
          <button
            class="star"
            :class="{ on: item.is_favorite }"
            :title="item.is_favorite ? '取消收藏' : '收藏'"
            @click.stop="scenario.toggleFavorite(item)"
          >
            ★
          </button>
        </div>
        <div class="row-meta muted">
          <span class="mono">{{ item.run_id }}</span>
          <span>{{ catalog.statusLabel(item.status) }}</span>
          <span>{{ catalog.modeLabel(item.mode) }}</span>
          <span>{{ catalog.formatLabel(item.format || item.chain) }}</span>
          <span>{{ item.platform_count }} 平台</span>
          <span>{{ Math.round(item.duration_sec) }}s</span>
        </div>
        <div v-if="item.tags.length" class="row-tags">
          <button
            v-for="tag in item.tags"
            :key="tag"
            class="chip tag-chip tiny-chip"
            :class="{ active: scenario.filters.tag === tag }"
            :title="`按标签「${tag}」筛选`"
            @click.stop="filterByTag(tag)"
          >
            #{{ tag }}
          </button>
        </div>
        <div class="row-foot muted">
          <span>{{ formatTime(item.created_at) }}</span>
          <div class="row-actions">
            <button
              class="btn btn-ghost tiny"
              :disabled="packagingId !== null"
              :title="`下载工程包 ${packageFileName(item.run_id)}`"
              @click.stop="downloadPackage(item)"
            >
              {{ packagingId === item.id ? '打包中…' : '工程包' }}
            </button>
            <button class="btn btn-ghost tiny" :disabled="docs.busy"
              @click.stop="docs.requestedRun = { scenario_id: item.id, run_id: item.run_id }">复制为文档</button>
            <button class="btn btn-ghost tiny" @click.stop="remove(item.id, item.run_id)">
              删除
            </button>
          </div>
        </div>
      </li>
    </ul>

    <div v-if="!scenario.items.length && !scenario.loadingList" class="empty">
      暂无方案。可点击右上「同步本地库」导入历史运行目录。
    </div>

    <button
      v-if="scenario.hasMore"
      class="btn load-more"
      :disabled="scenario.loadingList"
      @click="scenario.loadMore()"
    >
      {{ scenario.loadingList ? '加载中…' : '加载更多' }}
    </button>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.filters {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.filter-row {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 8px;
  align-items: center;
}

.filter-row-dual {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.fav-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}

.tag-filter {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.5);
}

.tag-filter-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  font-size: 11px;
}

.tag-cloud {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  max-height: 96px;
  overflow-y: auto;
}

.tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: rgba(56, 189, 248, 0.1);
  color: #bae6fd;
  font-size: 11px;
  line-height: 1.5;
  cursor: pointer;
}

.tag-chip:hover {
  border-color: var(--accent);
}

.tag-chip.active {
  background: var(--accent);
  border-color: var(--accent);
  color: #04121f;
  font-weight: 600;
}

.tag-count {
  font-size: 10px;
  opacity: 0.75;
}

.tiny-chip {
  padding: 0 6px;
  font-size: 10px;
}

.clear-tag {
  padding: 0 6px;
  border: 0;
  font-size: 11px;
  color: #fca5a5;
}

.tag-empty {
  margin: 0;
  font-size: 11px;
}

.row-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}

.summary {
  font-size: 11.5px;
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.row {
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.66);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.row:hover {
  border-color: var(--border-strong);
}

.row.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.row-head {
  display: flex;
  align-items: center;
  gap: 6px;
}

.title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
}

.star {
  border: 0;
  background: transparent;
  color: rgba(138, 160, 187, 0.5);
  cursor: pointer;
  font-size: 13px;
  line-height: 1;
  padding: 2px;
}

.star.on {
  color: #fbbf24;
}

.row-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11px;
  margin-top: 4px;
}

.row-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  margin-top: 3px;
}

.row-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 2px;
}

.tiny {
  padding: 0 6px;
  font-size: 11px;
  border: 0;
}

.load-more {
  width: 100%;
  justify-content: center;
}
</style>

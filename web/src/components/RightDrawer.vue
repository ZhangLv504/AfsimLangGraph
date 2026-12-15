<script setup lang="ts">
import ChecksPanel from '@/components/ChecksPanel.vue'
import DetailPanel from '@/components/DetailPanel.vue'
import ExplanationPanel from '@/components/ExplanationPanel.vue'
import SourcePanel from '@/components/SourcePanel.vue'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useUiStore } from '@/stores/ui'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const ui = useUiStore()

const tabs = [
  { key: 'detail', label: '平台详情' },
  { key: 'explain', label: '结果解释' },
  { key: 'checks', label: '验收检查' },
  { key: 'source', label: '工程源码' },
] as const
</script>

<template>
  <aside class="drawer" :class="{ collapsed: !ui.rightOpen }">
    <header class="head">
      <div class="title-block">
        <div class="title">
          {{ scenario.current?.title || (scenario.current ? scenario.current.run_id : '未选择方案') }}
        </div>
        <div v-if="scenario.current" class="meta muted">
          <span class="mono">{{ scenario.current.run_id }}</span>
          <span>{{ catalog.statusLabel(scenario.current.status) }}</span>
        </div>
      </div>
      <button class="btn btn-ghost" title="收起" @click="ui.toggleRight">✕</button>
    </header>

    <nav class="tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        class="tab"
        :class="{ active: ui.rightTab === tab.key }"
        @click="ui.rightTab = tab.key"
      >
        {{ tab.label }}
        <span v-if="tab.key === 'checks' && scenario.current" class="muted">
          {{ scenario.current.checks.filter((c) => c.ok).length }}/{{ scenario.current.checks.length }}
        </span>
      </button>
    </nav>

    <div class="body scroll">
      <div v-if="!scenario.current" class="empty">先在左侧选择一个历史方案，或提交新的想定</div>
      <template v-else>
        <DetailPanel v-if="ui.rightTab === 'detail'" />
        <ExplanationPanel v-else-if="ui.rightTab === 'explain'" />
        <ChecksPanel v-else-if="ui.rightTab === 'checks'" />
        <SourcePanel v-else />
      </template>
    </div>
  </aside>
</template>

<style scoped>
.drawer {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-left: 1px solid var(--border);
  background: var(--panel);
  overflow: hidden;
}

.drawer.collapsed > * {
  display: none;
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  flex: none;
}

.title-block {
  min-width: 0;
}

.title {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.meta {
  display: flex;
  gap: 8px;
  font-size: 11px;
  margin-top: 2px;
}

.tabs {
  display: flex;
  border-bottom: 1px solid var(--border);
  flex: none;
}

.tab {
  flex: 1;
  padding: 8px 4px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  font-size: 12px;
}

.tab:hover {
  color: var(--text);
}

.tab.active {
  color: var(--accent);
  border-bottom-color: var(--accent);
  background: var(--accent-soft);
}

.body {
  flex: 1;
  padding: 12px;
}
</style>

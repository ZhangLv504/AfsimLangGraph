<script setup lang="ts">
import ForceTree from '@/components/ForceTree.vue'
import HistoryPanel from '@/components/HistoryPanel.vue'
import NewScenarioPanel from '@/components/NewScenarioPanel.vue'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()

const tabs = [
  { key: 'history', label: '历史方案' },
  { key: 'new', label: '新建想定' },
  { key: 'force', label: '兵力树' },
] as const
</script>

<template>
  <aside class="drawer" :class="{ collapsed: !ui.leftOpen }">
    <nav class="tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        class="tab"
        :class="{ active: ui.leftTab === tab.key }"
        @click="ui.leftTab = tab.key"
      >
        {{ tab.label }}
      </button>
    </nav>
    <div class="body scroll">
      <NewScenarioPanel v-if="ui.leftTab === 'new'" />
      <HistoryPanel v-else-if="ui.leftTab === 'history'" />
      <ForceTree v-else />
    </div>
  </aside>
</template>

<style scoped>
.drawer {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--border);
  background: var(--panel);
  overflow: hidden;
}

.drawer.collapsed > * {
  display: none;
}

.tabs {
  display: flex;
  border-bottom: 1px solid var(--border);
  flex: none;
}

.tab {
  flex: 1;
  padding: 9px 4px;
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

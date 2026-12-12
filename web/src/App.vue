<script setup lang="ts">
import { onMounted, watch } from 'vue'
import { api } from '@/api/client'
import CompareGlobe from '@/components/CompareGlobe.vue'
import GlobeCanvas from '@/components/GlobeCanvas.vue'
import LeftDrawer from '@/components/LeftDrawer.vue'
import RightDrawer from '@/components/RightDrawer.vue'
import TimelineBar from '@/components/TimelineBar.vue'
import TopBar from '@/components/TopBar.vue'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useTaskStore } from '@/stores/task'
import { useUiStore } from '@/stores/ui'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const task = useTaskStore()
const ui = useUiStore()

onMounted(async () => {
  await catalog.load()
  if (catalog.error) ui.notify(`后端不可达：${catalog.error}`, 'error')
  else if (catalog.health?.checks.database.ok === false) {
    ui.notify('数据库不可用：检索与三维加载会受限', 'error')
  }
  await scenario.loadList()
})

// 选中方案 → 拉 CZML → 重建三维场景
watch(
  () => scenario.selectedId,
  async (id) => {
    if (id === null) {
      scene.clear()
      return
    }
    try {
      const czml = await api.czml(id)
      await scene.load(czml, scenario.current?.platforms ?? [])
    } catch (cause) {
      ui.notify(cause instanceof Error ? cause.message : String(cause), 'error')
    }
  },
)

// 失败报告也会入库，只有确认可交付时才自动切换当前方案。
watch(
  () => task.scenarioId,
  async (id) => {
    if (!id) return
    await scenario.loadList()
    if (id !== task.scenarioId || task.deliverable !== true) return
    const detail = await scenario.select(id)
    if (!detail || id !== task.scenarioId) return
    ui.leftTab = 'force'
    ui.rightTab = 'detail'
    ui.notify(task.message)
  },
)

watch(
  () => scenario.error,
  (text) => text && ui.notify(text, 'error'),
)
watch(
  () => scene.error,
  (text) => text && ui.notify(text, 'error'),
)
</script>

<template>
  <div class="shell">
    <TopBar />
    <div
      class="workspace"
      :class="{ 'left-closed': !ui.leftOpen, 'right-closed': !ui.rightOpen }"
    >
      <LeftDrawer />
      <div class="globe-split">
        <GlobeCanvas />
        <CompareGlobe v-if="ui.compareOpen" />
      </div>
      <RightDrawer />
    </div>
    <TimelineBar />
    <transition name="fade">
      <div v-if="ui.toast" class="toast" :class="ui.toastKind">{{ ui.toast }}</div>
    </transition>
  </div>
</template>

<style scoped>
.shell {
  display: grid;
  grid-template-rows: 46px minmax(0, 1fr) 68px;
  height: 100%;
}

.workspace {
  display: grid;
  grid-template-columns: 332px minmax(0, 1fr) 382px;
  min-height: 0;
  transition: grid-template-columns 0.18s ease;
}

.workspace.left-closed {
  grid-template-columns: 0 minmax(0, 1fr) 382px;
}

.workspace.right-closed {
  grid-template-columns: 332px minmax(0, 1fr) 0;
}

.workspace.left-closed.right-closed {
  grid-template-columns: 0 minmax(0, 1fr) 0;
}

.globe-split {
  display: flex;
  min-width: 0;
  min-height: 0;
}

.globe-split > * {
  flex: 1 1 0;
  min-width: 0;
}

.toast {
  position: fixed;
  left: 50%;
  bottom: 96px;
  transform: translateX(-50%);
  padding: 8px 18px;
  border-radius: 8px;
  background: rgba(15, 27, 44, 0.96);
  border: 1px solid var(--border-strong);
  z-index: 60;
  max-width: 70vw;
}

.toast.error {
  border-color: var(--danger);
  color: #fca5a5;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>

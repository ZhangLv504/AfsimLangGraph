<script setup lang="ts">
// 并排对比画布：独立的第二个 Viewer 加载另一个方案的 CZML。
// 时钟不独立播放，而是镜像主画布的 currentTime（播放/拖动/复位都跟随），
// 这样两边在同一仿真时刻上对比；相机各自独立，方便分别拉近看细节。
import * as Cesium from 'cesium'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '@/api/client'
import { defaultVisibility } from '@/cesium/layers'
import { createViewer, destroyViewer } from '@/cesium/viewer'
import {
  applyDestroyed,
  collectDestroyed,
  configureClustering,
  focusPlatforms,
  loadCzml,
  setClockTime,
  type DestroyedEntry,
} from '@/cesium/scenario'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useUiStore } from '@/stores/ui'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const ui = useUiStore()

const host = ref<HTMLDivElement | null>(null)
const loading = ref(false)
const title = ref('')

let viewer: Cesium.Viewer | null = null
let destroyedEntries: DestroyedEntry[] = []

// 候选方案：已加载的历史列表里排除主画布当前方案
const candidates = computed(() =>
  scenario.items.filter((item) => item.id !== scenario.selectedId),
)
const compareTitle = computed(
  () =>
    title.value ||
    candidates.value.find((item) => item.id === ui.compareId)?.title ||
    '',
)

// 面板首次打开且未选过时，默认选列表第一个候选
function ensureSelection(): void {
  if (ui.compareId !== null) return
  const first = candidates.value[0]
  if (first) ui.compareId = first.id
}

async function loadCompare(id: number): Promise<void> {
  if (!viewer) return
  loading.value = true
  try {
    const [czml, detail] = await Promise.all([
      api.czml(id),
      api.getScenario(id).catch(() => null),
    ])
    title.value = detail?.title ?? ''
    const source = await loadCzml(viewer, czml, defaultVisibility())
    destroyedEntries = collectDestroyed(source)
    applyDestroyed(destroyedEntries, scene.currentTime, true)
    configureClustering(source)
    setClockTime(viewer, scene.currentTime)
    if (detail) focusPlatforms(viewer, detail.platforms)
  } catch (cause) {
    ui.notify(
      `对比方案加载失败：${cause instanceof Error ? cause.message : String(cause)}`,
      'error',
    )
  } finally {
    loading.value = false
  }
}

watch(
  () => catalog.cesium,
  async (config) => {
    if (!config || viewer) return
    await nextTick()
    if (!host.value) return
    viewer = createViewer(host.value, config, (mode) => catalog.setImagery(mode))
    ensureSelection()
    if (ui.compareId !== null) await loadCompare(ui.compareId)
  },
  { immediate: true },
)

// 列表晚到（首次打开时历史还没加载完）时补选默认候选
watch(candidates, ensureSelection)

watch(
  () => ui.compareId,
  (id) => {
    if (id !== null && viewer) void loadCompare(id)
  },
)

// 时钟镜像：主画布时间一变，对比画布跟到同一时刻（毁伤状态同步应用）
watch(
  () => scene.currentTime,
  (seconds) => {
    if (!viewer) return
    setClockTime(viewer, seconds)
    applyDestroyed(destroyedEntries, seconds, true)
  },
)

onBeforeUnmount(() => {
  destroyViewer(viewer)
  viewer = null
  destroyedEntries = []
})
</script>

<template>
  <section class="compare-globe">
    <div ref="host" class="canvas"></div>

    <div class="compare-bar">
      <span class="compare-label">对比</span>
      <select
        class="select compare-select"
        :value="ui.compareId ?? ''"
        @change="ui.compareId = Number(($event.target as HTMLSelectElement).value) || null"
      >
        <option value="" disabled>选择方案…</option>
        <option v-for="item in candidates" :key="item.id" :value="item.id">
          {{ item.title || item.run_id }}
        </option>
      </select>
      <button class="btn btn-ghost" @click="ui.closeCompare">关闭对比</button>
    </div>

    <div v-if="loading" class="compare-hint">正在加载对比方案…</div>
    <div v-else-if="compareTitle" class="compare-title">{{ compareTitle }}</div>
  </section>
</template>

<style scoped>
.compare-globe {
  position: relative;
  min-width: 0;
  border-left: 1px solid var(--border-strong);
}

.canvas {
  position: absolute;
  inset: 0;
}

.compare-bar {
  position: absolute;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  max-width: calc(100% - 16px);
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: rgba(8, 15, 26, 0.9);
  z-index: 5;
}

.compare-label {
  font-size: 12px;
  font-weight: 600;
  color: #bae6fd;
}

.compare-select {
  max-width: 200px;
  height: 28px;
}

.compare-hint,
.compare-title {
  position: absolute;
  left: 14px;
  bottom: 12px;
  max-width: 60%;
  padding: 5px 10px;
  border-radius: 8px;
  background: rgba(8, 15, 26, 0.82);
  border: 1px solid var(--border);
  color: var(--muted);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  z-index: 5;
  pointer-events: none;
}
</style>

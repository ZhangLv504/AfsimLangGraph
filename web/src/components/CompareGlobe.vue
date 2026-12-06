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
  clearScenario,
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
// 异步加载序号：快速切方案/关闭面板时让过期请求自然失效（见 isCurrentLoad）
let loadSeq = 0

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

/** 本次加载是否仍有效：序号未被新请求/卸载取代、Viewer 存活且仍选中该方案。 */
function isCurrentLoad(id: number, seq: number): boolean {
  return (
    seq === loadSeq &&
    viewer !== null &&
    !viewer.isDestroyed() &&
    ui.compareId === id
  )
}

async function loadCompare(id: number): Promise<void> {
  if (!viewer) return
  const seq = ++loadSeq
  loading.value = true
  try {
    const [czml, detail] = await Promise.all([
      api.czml(id),
      api.getScenario(id).catch(() => null),
    ])
    if (!isCurrentLoad(id, seq)) return
    title.value = detail?.title ?? ''
    const source = await loadCzml(
      viewer,
      czml,
      defaultVisibility(),
      () => isCurrentLoad(id, seq),
    )
    if (!isCurrentLoad(id, seq)) return
    destroyedEntries = collectDestroyed(source)
    applyDestroyed(destroyedEntries, scene.currentTime, true)
    configureClustering(source)
    setClockTime(viewer, scene.currentTime)
    if (detail) focusPlatforms(viewer, detail.platforms)
  } catch (cause) {
    if (seq !== loadSeq) return
    ui.notify(
      `对比方案加载失败：${cause instanceof Error ? cause.message : String(cause)}`,
      'error',
    )
  } finally {
    if (seq === loadSeq) loading.value = false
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
    if (id !== null) {
      if (viewer) void loadCompare(id)
      return
    }
    // 无候选可选（列表为空或只剩主画布方案）时清空画布，避免残留旧方案
    loadSeq += 1
    destroyedEntries = []
    title.value = ''
    if (viewer && !viewer.isDestroyed()) clearScenario(viewer)
  },
)

// 主画布切到正在对比的同一方案时，对比侧自动换到第一个候选（保持两侧不同，
// 下拉框的选项也始终包含当前值）
watch(
  () => scenario.selectedId,
  (selected) => {
    if (selected === null || ui.compareId !== selected) return
    ui.compareId = null
    ensureSelection()
  },
)

// 时钟镜像：主画布时间一变，对比画布跟到同一时刻（毁伤状态同步应用）
watch(
  () => scene.currentTime,
  (seconds) => {
    if (!viewer || viewer.isDestroyed()) return
    setClockTime(viewer, seconds)
    applyDestroyed(destroyedEntries, seconds, true)
  },
)

onBeforeUnmount(() => {
  loadSeq += 1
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
    <div v-else-if="!candidates.length" class="compare-hint">暂无可对比的其他方案</div>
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

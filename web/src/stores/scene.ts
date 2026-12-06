// 三维场景状态：Viewer 句柄、数据源、时间轴、图层可见性与选中联动。
// Cesium 对象体量大，一律 shallowRef + markRaw，避免被 Vue 深度劫持。

import * as Cesium from 'cesium'
import { defineStore } from 'pinia'
import { markRaw, reactive, ref, shallowRef } from 'vue'
import type { Platform } from '@/api/types'
import {
  LAYER_KEYS,
  applyLayers,
  countLayers,
  defaultVisibility,
  type LayerKey,
  type LayerVisibility,
} from '@/cesium/layers'
import {
  applyDestroyed,
  clockDuration,
  clockSeconds,
  collectDestroyed,
  configureClustering,
  focusEntity,
  focusPlatforms,
  focusPoint,
  loadCzml,
  pickEntityId,
  setClockTime,
  type DestroyedEntry,
} from '@/cesium/scenario'

function emptyCounts(): Record<LayerKey, number> {
  return Object.fromEntries(LAYER_KEYS.map((key) => [key, 0])) as Record<LayerKey, number>
}

export const useSceneStore = defineStore('scene', () => {
  const viewer = shallowRef<Cesium.Viewer | null>(null)
  const dataSource = shallowRef<Cesium.CzmlDataSource | null>(null)
  const ready = ref(false)
  const loading = ref(false)
  const error = ref('')

  const visibility = reactive<LayerVisibility>(defaultVisibility())
  const counts = reactive<Record<LayerKey, number>>(emptyCounts())

  const duration = ref(0)
  const currentTime = ref(0)
  const playing = ref(false)
  const multiplier = ref(1)

  const platforms = ref<Platform[]>([])
  const selected = ref('')

  let clockBound = false
  // 毁伤状态只在整秒跨界时重算一次；拖动（setTime）与图层开关时立即重算
  let destroyedEntries: DestroyedEntry[] = []
  let lastDestroyedSecond = -1

  function attach(instance: Cesium.Viewer): void {
    viewer.value = markRaw(instance)
    ready.value = true
    if (!clockBound) {
      clockBound = true
      // 只在时间真的走了才写状态，避免 60Hz 刷新拖垮整棵组件树
      instance.clock.onTick.addEventListener((clock) => {
        const seconds = clockSeconds(instance)
        if (Math.abs(seconds - currentTime.value) >= 0.05) currentTime.value = seconds
        if (clock.multiplier !== multiplier.value) multiplier.value = clock.multiplier
        if (clock.shouldAnimate !== playing.value) playing.value = clock.shouldAnimate
        const wholeSecond = Math.floor(seconds)
        if (wholeSecond !== lastDestroyedSecond) {
          lastDestroyedSecond = wholeSecond
          applyDestroyed(destroyedEntries, seconds, visibility.platforms)
        }
      })
    }
  }

  function detach(): void {
    viewer.value = null
    dataSource.value = null
    ready.value = false
    clockBound = false
    platforms.value = []
    selected.value = ''
    duration.value = 0
    currentTime.value = 0
    destroyedEntries = []
    lastDestroyedSecond = -1
    Object.assign(counts, emptyCounts())
  }

  async function load(czml: unknown[], scenes: Platform[]): Promise<void> {
    const instance = viewer.value
    if (!instance) return
    loading.value = true
    error.value = ''
    try {
      const source = await loadCzml(instance, czml, visibility)
      dataSource.value = markRaw(source)
      destroyedEntries = collectDestroyed(source)
      lastDestroyedSecond = -1
      applyDestroyed(destroyedEntries, 0, visibility.platforms)
      // 百级平台先聚类看分布，拉近自动展开（阈值见 CLUSTER_THRESHOLD）
      configureClustering(source)
      Object.assign(counts, countLayers(source))
      platforms.value = scenes
      duration.value = clockDuration(instance)
      currentTime.value = 0
      playing.value = false
      selected.value = ''
      focusPlatforms(instance, scenes)
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause)
    } finally {
      loading.value = false
    }
  }

  function setLayer(key: LayerKey, visible: boolean): void {
    visibility[key] = visible
    if (dataSource.value) applyLayers(dataSource.value, visibility)
    // 平台层开关会覆盖全部 show，毁伤状态必须按当前时钟重新压一遍
    if (key === 'platforms') applyDestroyed(destroyedEntries, currentTime.value, visible)
  }

  function toggleLayer(key: LayerKey): void {
    setLayer(key, !visibility[key])
  }

  function setTime(seconds: number): void {
    if (!viewer.value) return
    setClockTime(viewer.value, seconds)
    currentTime.value = seconds
    // 暂停时拖动没有逐帧 tick，毁伤状态在这里同步应用
    applyDestroyed(destroyedEntries, seconds, visibility.platforms)
    lastDestroyedSecond = Math.floor(seconds)
  }

  function setPlaying(value: boolean): void {
    playing.value = value
    if (viewer.value) viewer.value.clock.shouldAnimate = value
  }

  function togglePlaying(): void {
    setPlaying(!playing.value)
  }

  function setMultiplier(value: number): void {
    multiplier.value = value
    if (viewer.value) viewer.value.clock.multiplier = value
  }

  function restart(): void {
    setTime(0)
    setPlaying(false)
  }

  function focus(name: string): void {
    if (!viewer.value) return
    selected.value = name
    focusEntity(viewer.value, name)
  }

  function focusLocation(lon: number, lat: number, alt = 0): void {
    if (!viewer.value) return
    focusPoint(viewer.value, lon, lat, alt)
  }

  function focusAll(): void {
    if (!viewer.value || platforms.value.length === 0) return
    focusPlatforms(viewer.value, platforms.value)
  }

  function pick(screen: Cesium.Cartesian2): string {
    if (!viewer.value) return ''
    const id = pickEntityId(viewer.value, screen)
    if (!id) return ''
    // 航路/包线等实体也可被选中，取其归属平台名
    if (id.startsWith('plat-')) {
      selected.value = id.slice('plat-'.length)
      return selected.value
    }
    const source = dataSource.value
    const entity = source?.entities.getById(id)
    const platformName = entity?.properties?.['platform']?.getValue?.()
    return typeof platformName === 'string' ? platformName : ''
  }

  function clear(): void {
    platforms.value = []
    selected.value = ''
    dataSource.value = null
    duration.value = 0
    currentTime.value = 0
    destroyedEntries = []
    lastDestroyedSecond = -1
    Object.assign(counts, emptyCounts())
  }

  return {
    viewer,
    dataSource,
    ready,
    loading,
    error,
    visibility,
    counts,
    duration,
    currentTime,
    playing,
    multiplier,
    platforms,
    selected,
    attach,
    detach,
    load,
    clear,
    setLayer,
    toggleLayer,
    setTime,
    setPlaying,
    togglePlaying,
    setMultiplier,
    restart,
    focus,
    focusAll,
    focusLocation,
    pick,
  }
})

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { CatalogMeta, CesiumConfig, Health } from '@/api/types'

export const useCatalogStore = defineStore('catalog', () => {
  const meta = ref<CatalogMeta | null>(null)
  const cesium = ref<CesiumConfig | null>(null)
  const health = ref<Health | null>(null)
  const error = ref('')
  // 影像实际来源（由 Viewer 回调写入）：不能只看有没有 Token，瓦片失败要如实降级
  const imageryMode = ref<'ion' | 'offline' | ''>('')

  function setImagery(mode: 'ion' | 'offline'): void {
    imageryMode.value = mode
  }

  const statusOptions = computed(() => meta.value?.statuses ?? [])
  const chainOptions = computed(
    () =>
      meta.value?.chains ?? [
        { key: 'auto', label: '自动' },
        { key: 'laydown', label: '部署态' },
      ],
  )
  const sideColor = (side: string): string =>
    meta.value?.side_colors?.[side] ?? '#94a3b8'
  const sideLabel = (side: string): string =>
    meta.value?.sides.find((item) => item.key === side)?.label ?? side
  const statusLabel = (status: string): string =>
    meta.value?.statuses.find((item) => item.key === status)?.label ?? status
  const statusColor = (status: string): string =>
    meta.value?.statuses.find((item) => item.key === status)?.color ?? '#94a3b8'

  async function load(): Promise<void> {
    try {
      const [metaValue, cesiumValue, healthValue] = await Promise.all([
        api.catalog(),
        api.cesiumConfig(),
        api.health().catch(() => null),
      ])
      meta.value = metaValue
      cesium.value = cesiumValue
      health.value = healthValue
      error.value = ''
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause)
    }
  }

  return {
    meta,
    cesium,
    health,
    error,
    imageryMode,
    setImagery,
    statusOptions,
    chainOptions,
    sideColor,
    sideLabel,
    statusLabel,
    statusColor,
    load,
  }
})

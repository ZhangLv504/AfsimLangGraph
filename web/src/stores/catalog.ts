import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { CatalogMeta, CesiumConfig, EnvDiagnostics, Health } from '@/api/types'

const HISTORICAL_MODE_LABELS: Record<string, string> = {
  laydown: '纯态势必达（laydown）',
  tactic: '战术行为（tactic）',
  standard: '标准（历史 standard）',
  pure: '纯净基础（历史 pure）',
  legacy: '行为兜底（历史 legacy）',
}

const FORMAT_LABELS: Record<string, string> = {
  single: '单文件（single）',
  blueprint: '三层蓝图（blueprint）',
  laydown: '单文件（历史 laydown）',
  auto: '单文件（历史 auto）',
  asset: '资产基线（asset）',
}

const BEHAVIOR_LAYER_LABELS: Record<string, string> = {
  none: '无行为（none）',
  L1_macro: 'L1 受控宏',
  L2_atomic: 'L2 原子积木',
  L3_free: 'L3 自由脚本',
  degraded: '行为降级回退',
}

export const useCatalogStore = defineStore('catalog', () => {
  const meta = ref<CatalogMeta | null>(null)
  const cesium = ref<CesiumConfig | null>(null)
  const health = ref<Health | null>(null)
  const error = ref('')
  // S2-1 环境诊断：独立加载，不阻塞首屏字典；顶栏状态点与弹窗共用同一份报告
  const envReport = ref<EnvDiagnostics | null>(null)
  const envLoading = ref(false)
  const envError = ref('')
  const envStatus = computed(() => envReport.value?.status ?? '')
  // 影像实际来源（由 Viewer 回调写入）：不能只看有没有 Token，瓦片失败要如实降级
  const imageryMode = ref<'ion' | 'offline' | ''>('')

  function setImagery(mode: 'ion' | 'offline'): void {
    imageryMode.value = mode
  }

  const statusOptions = computed(() => meta.value?.statuses ?? [])
  const formatOptions = computed(
    () =>
      meta.value?.formats ??
      meta.value?.chains ?? [
        { key: 'single', label: '单文件（single）' },
        { key: 'blueprint', label: '三层蓝图（blueprint）' },
      ],
  )
  const modeOptions = computed(() => {
    const modes = meta.value?.modes ?? {
      laydown: '纯态势必达（laydown）',
      tactic: '战术行为（tactic）',
    }
    return Object.entries(modes).map(([key, label]) => ({ key, label }))
  })
  const sideColor = (side: string): string =>
    meta.value?.side_colors?.[side] ?? '#94a3b8'
  const sideLabel = (side: string): string =>
    meta.value?.sides.find((item) => item.key === side)?.label ?? side
  const statusLabel = (status: string): string =>
    meta.value?.statuses.find((item) => item.key === status)?.label ?? status
  const statusColor = (status: string): string =>
    meta.value?.statuses.find((item) => item.key === status)?.color ?? '#94a3b8'
  const modeLabel = (mode: string): string =>
    meta.value?.modes?.[mode] ?? HISTORICAL_MODE_LABELS[mode] ?? (mode || '—')
  const formatLabel = (fmt: string): string =>
    formatOptions.value.find((item) => item.key === fmt)?.label ??
    FORMAT_LABELS[fmt] ??
    (fmt || '—')
  const behaviorLayerLabel = (layer: string | undefined): string =>
    BEHAVIOR_LAYER_LABELS[layer || 'none'] ?? (layer || 'none')

  async function loadEnvDiagnostics(): Promise<void> {
    if (envLoading.value) return
    envLoading.value = true
    try {
      envReport.value = await api.envDiagnostics()
      envError.value = ''
    } catch (cause) {
      envError.value = cause instanceof Error ? cause.message : String(cause)
    } finally {
      envLoading.value = false
    }
  }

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
    envReport,
    envLoading,
    envError,
    envStatus,
    loadEnvDiagnostics,
    imageryMode,
    setImagery,
    statusOptions,
    formatOptions,
    modeOptions,
    sideColor,
    sideLabel,
    statusLabel,
    statusColor,
    modeLabel,
    formatLabel,
    behaviorLayerLabel,
    load,
  }
})

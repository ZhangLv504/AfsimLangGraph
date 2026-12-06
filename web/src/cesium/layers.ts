// 图层治理：把 CZML 实体按 `properties.kind` 归到 6 个图层，
// 与后端 `viz/czml.py` 的实体前缀一一对应，工具栏开关直接作用于实体 show。

import type { CzmlDataSource, Entity } from 'cesium'

export const LAYER_KEYS = [
  'platforms',
  'orbits',
  'envelopes',
  'topology',
  'areas',
  'events',
] as const

export type LayerKey = (typeof LAYER_KEYS)[number]
export type LayerVisibility = Record<LayerKey, boolean>

export const LAYER_LABELS: Record<LayerKey, string> = {
  platforms: '平台与航路',
  orbits: '卫星轨道',
  envelopes: '探测/火力包线',
  topology: '编组与指挥链',
  areas: '任务区/禁飞区',
  events: '仿真事件',
}

const KIND_TO_LAYER: Record<string, LayerKey> = {
  platform: 'platforms',
  route: 'platforms',
  'altitude-drop': 'platforms',
  orbit: 'orbits',
  'ground-track': 'orbits',
  'envelope-radar': 'envelopes',
  'envelope-weapon': 'envelopes',
  topology: 'topology',
  area: 'areas',
  event: 'events',
}

export function defaultVisibility(): LayerVisibility {
  return {
    platforms: true,
    orbits: true,
    envelopes: true,
    topology: true,
    areas: true,
    events: true,
  }
}

function kindOf(entity: Entity): string {
  const property = entity.properties
  if (!property) return ''
  const value = property['kind']
  if (!value) return ''
  try {
    return String(value.getValue() ?? '')
  } catch {
    return ''
  }
}

export function layerOf(entity: Entity): LayerKey | null {
  const kind = kindOf(entity)
  if (!kind) {
    // 没有 kind 的实体（如 CZML 文档包）跟随平台层，避免永久隐藏
    return null
  }
  return KIND_TO_LAYER[kind] ?? null
}

export function applyLayers(
  dataSource: CzmlDataSource,
  visibility: LayerVisibility,
): void {
  for (const entity of dataSource.entities.values) {
    const layer = layerOf(entity)
    if (layer === null) continue
    entity.show = visibility[layer]
  }
}

export function countLayers(dataSource: CzmlDataSource): Record<LayerKey, number> {
  const counts = Object.fromEntries(LAYER_KEYS.map((key) => [key, 0])) as Record<
    LayerKey,
    number
  >
  for (const entity of dataSource.entities.values) {
    const layer = layerOf(entity)
    if (layer) counts[layer] += 1
  }
  return counts
}

export function entityLayerByName(
  dataSource: CzmlDataSource,
  name: string,
): LayerKey | null {
  const entity = dataSource.entities.getById(name)
  return entity ? layerOf(entity) : null
}

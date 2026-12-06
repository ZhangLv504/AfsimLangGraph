// 方案加载与相机联动：加载 CZML 数据源、按图层治理可见性、实体拾取与飞行定位。

import * as Cesium from 'cesium'
import type { Platform } from '@/api/types'
import { applyLayers, type LayerVisibility } from './layers'

/** 平台实体达到该数量才启用聚簇：小场景逐个看军标，大场景先看分布。 */
export const CLUSTER_THRESHOLD = 80

function isPlatformEntity(entity: Cesium.Entity): boolean {
  if (!entity.billboard) return false
  const kind = entity.properties?.['kind']?.getValue()
  return kind === 'platform'
}

/** 统计平台实体数（聚簇开关的判定依据）。 */
export function platformEntityCount(dataSource: Cesium.CzmlDataSource): number {
  let count = 0
  for (const entity of dataSource.entities.values) {
    if (isPlatformEntity(entity)) count += 1
  }
  return count
}

/**
 * 大场景实体聚簇：平台数达阈值时开启 Cesium 原生 clustering，簇以通用军标
 * + 数量标签显示，缩放拉近后自动展开为单个平台。返回是否实际启用。
 */
export function configureClustering(
  dataSource: Cesium.CzmlDataSource,
  threshold: number = CLUSTER_THRESHOLD,
): boolean {
  if (platformEntityCount(dataSource) < threshold) return false
  const clustering = dataSource.clustering
  clustering.enabled = true
  clustering.pixelRange = 80
  clustering.minimumClusterSize = 2
  clustering.clusterEvent.addEventListener((entities, cluster) => {
    // Cesium 类型里 cluster.billboard 声明为 Billboard 且图属性是 Property
    // 包装，运行时直接赋普通值即可（内部转 ConstantProperty），故按普通
    // 字段结构收窄；billboard 缺失时只显示数量标签
    const bb = cluster.billboard as unknown as
      | {
          image?: string
          color?: Cesium.Color
          scale?: number
          horizontalOrigin?: Cesium.HorizontalOrigin
          verticalOrigin?: Cesium.VerticalOrigin
          show?: boolean
        }
      | undefined
    if (bb) {
      bb.image = '/icons/generic.svg'
      bb.color = Cesium.Color.fromCssColorString('#e0f2fe')
      bb.scale = 1.15
      bb.horizontalOrigin = Cesium.HorizontalOrigin.CENTER
      bb.verticalOrigin = Cesium.VerticalOrigin.CENTER
      bb.show = true
    }
    cluster.label.text = String(entities.length)
    cluster.label.font = 'bold 13px "Segoe UI", "Microsoft YaHei", sans-serif'
    cluster.label.fillColor = Cesium.Color.fromCssColorString('#f8fafc')
    cluster.label.outlineColor = Cesium.Color.fromCssColorString('#0f172a')
    cluster.label.outlineWidth = 3
    cluster.label.style = Cesium.LabelStyle.FILL_AND_OUTLINE
    cluster.label.pixelOffset = new Cesium.Cartesian2(0, 0)
    cluster.label.horizontalOrigin = Cesium.HorizontalOrigin.CENTER
    cluster.label.verticalOrigin = Cesium.VerticalOrigin.CENTER
    cluster.label.show = true
  })
  return true
}

/** 切换方案前必须清空数据源，释放 WebGL 资源。 */
export function clearScenario(viewer: Cesium.Viewer): void {
  viewer.dataSources.removeAll(true)
}

export async function loadCzml(
  viewer: Cesium.Viewer,
  packets: unknown[],
  visibility: LayerVisibility,
  isCurrent?: () => boolean,
): Promise<Cesium.CzmlDataSource> {
  clearScenario(viewer)
  const dataSource = await Cesium.CzmlDataSource.load(packets as never)
  // 异步加载期间调用方可能已切换方案或销毁 Viewer（如对比面板快速切方案）：
  // 过期结果不挂载，避免新旧两个数据源叠加或对已销毁 Viewer 操作
  if (isCurrent && !isCurrent()) return dataSource
  await viewer.dataSources.add(dataSource)
  applyLayers(dataSource, visibility)
  // 数据源自带 clock 时 Viewer 会接管时间轴；这里统一回到起点并暂停
  viewer.clock.currentTime = viewer.clock.startTime.clone()
  viewer.clock.shouldAnimate = false
  viewer.clock.multiplier = 1
  return dataSource
}

export function focusEntity(viewer: Cesium.Viewer, name: string): boolean {
  const dataSource = viewer.dataSources.get(0) as Cesium.CzmlDataSource | undefined
  const entity = dataSource?.entities.getById(`plat-${name}`)
  if (!entity) return false
  viewer.flyTo(entity, {
    duration: 1.4,
    offset: new Cesium.HeadingPitchRange(
      0,
      Cesium.Math.toRadians(-45),
      45_000,
    ),
  })
  return true
}

/** 把相机拉到全部兵力的包围球，作为方案加载后的默认视角。 */
export function focusPlatforms(viewer: Cesium.Viewer, platforms: Platform[]): void {
  const positions = platforms
    .filter((item) => item.lon !== null && item.lat !== null)
    .map((item) =>
      Cesium.Cartesian3.fromDegrees(item.lon ?? 0, item.lat ?? 0, item.alt_m ?? 0),
    )
  if (positions.length === 0) return
  const sphere = Cesium.BoundingSphere.fromPoints(positions)
  viewer.camera.flyToBoundingSphere(sphere, {
    duration: 1.6,
    offset: new Cesium.HeadingPitchRange(
      0,
      Cesium.Math.toRadians(-58),
      Math.max(sphere.radius * 4.2, 180_000),
    ),
  })
}

export function focusPoint(
  viewer: Cesium.Viewer,
  lon: number,
  lat: number,
  alt = 0,
): void {
  viewer.camera.flyTo({
    destination: Cesium.Cartesian3.fromDegrees(lon, lat, Math.max(alt, 0) + 90_000),
    orientation: {
      heading: 0,
      pitch: Cesium.Math.toRadians(-55),
      roll: 0,
    },
    duration: 1.2,
  })
}

/** 屏幕拾取：返回实体 id（如 `plat-red_fighter_1`），空白处返回 null。 */
export function pickEntityId(
  viewer: Cesium.Viewer,
  position: Cesium.Cartesian2,
): string | null {
  const picked = viewer.scene.pick(position) as { id?: Cesium.Entity } | undefined
  const id = picked?.id?.id
  return typeof id === 'string' ? id : null
}

/** 平台毁伤条目：实体与其被毁时刻（来自 CZML 属性 `destroyed_at_sec`）。 */
export interface DestroyedEntry {
  entity: Cesium.Entity
  atSec: number
}

/** 收集全部带 `destroyed_at_sec` 的平台实体（卫星包同样有这个属性）。 */
export function collectDestroyed(dataSource: Cesium.CzmlDataSource): DestroyedEntry[] {
  const rows: DestroyedEntry[] = []
  for (const entity of dataSource.entities.values) {
    const value = entity.properties?.['destroyed_at_sec']?.getValue()
    if (typeof value === 'number' && Number.isFinite(value)) {
      rows.push({ entity, atSec: value })
    }
  }
  return rows
}

/**
 * 按当前时钟应用毁伤状态：越过毁伤时刻的平台实体隐藏（残骸标记是独立
 * 实体，继续显示到场景结束），时刻之前且平台层开启时恢复可见。只在整秒
 * 变化或拖动时调用，不进逐帧路径。
 */
export function applyDestroyed(
  entries: DestroyedEntry[],
  seconds: number,
  platformsVisible: boolean,
): void {
  for (const entry of entries) {
    entry.entity.show = platformsVisible && seconds < entry.atSec
  }
}

export function setClockTime(viewer: Cesium.Viewer, seconds: number): void {
  const start = viewer.clock.startTime
  const stop = viewer.clock.stopTime
  const target = Cesium.JulianDate.addSeconds(start, seconds, new Cesium.JulianDate())
  const clamped = Cesium.JulianDate.lessThan(target, start)
    ? start.clone()
    : Cesium.JulianDate.greaterThan(target, stop)
      ? stop.clone()
      : target
  viewer.clock.currentTime = clamped
}

export function clockSeconds(viewer: Cesium.Viewer): number {
  return Cesium.JulianDate.secondsDifference(
    viewer.clock.currentTime,
    viewer.clock.startTime,
  )
}

export function clockDuration(viewer: Cesium.Viewer): number {
  return Math.max(
    Cesium.JulianDate.secondsDifference(viewer.clock.stopTime, viewer.clock.startTime),
    0,
  )
}

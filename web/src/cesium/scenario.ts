// 方案加载与相机联动：加载 CZML 数据源、按图层治理可见性、实体拾取与飞行定位。

import * as Cesium from 'cesium'
import type { Platform } from '@/api/types'
import { applyLayers, type LayerVisibility } from './layers'

/** 切换方案前必须清空数据源，释放 WebGL 资源。 */
export function clearScenario(viewer: Cesium.Viewer): void {
  viewer.dataSources.removeAll(true)
}

export async function loadCzml(
  viewer: Cesium.Viewer,
  packets: unknown[],
  visibility: LayerVisibility,
): Promise<Cesium.CzmlDataSource> {
  clearScenario(viewer)
  const dataSource = await Cesium.CzmlDataSource.load(packets as never)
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

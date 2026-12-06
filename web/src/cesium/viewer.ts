// 地球初始化：有 Ion Token 走在线影像，失败或离线时降级为内置网格底图。
// 核心兵力、航路与包线全部来自 CZML，不依赖外网，因此离线也能看到完整态势。

import * as Cesium from 'cesium'
import type { CesiumConfig } from '@/api/types'

const OFFLINE_BACKGROUND = '#0b1a2b'
const OFFLINE_GRID = '#2a4f74'
const OFFLINE_GLOW = '#183653'

/** 影像来源：`ion` 在线、`offline` 内置网格。 */
export type ImageryMode = 'ion' | 'offline'

function addOfflineGrid(viewer: Cesium.Viewer): Cesium.ImageryLayer {
  return viewer.imageryLayers.addImageryProvider(
    new Cesium.GridImageryProvider({
      cells: 8,
      color: Cesium.Color.fromCssColorString(OFFLINE_GRID),
      glowColor: Cesium.Color.fromCssColorString(OFFLINE_GLOW),
      glowWidth: 4,
      backgroundColor: Cesium.Color.fromCssColorString(OFFLINE_BACKGROUND),
    }),
  )
}

/**
 * 创建地球。
 *
 * @param onImagery 影像来源变化回调：在线瓦片连续失败 3 次即判定为离线并回退网格，
 *                   前端据此把「在线影像」标签改成「离线网格底图」，不谎报状态。
 */
export function createViewer(
  container: HTMLElement,
  config: CesiumConfig,
  onImagery?: (mode: ImageryMode) => void,
): Cesium.Viewer {
  const token = config.ion_token?.trim() ?? ''
  if (token) {
    Cesium.Ion.defaultAccessToken = token
  }

  const viewer = new Cesium.Viewer(container, {
    baseLayer: false,
    baseLayerPicker: false,
    geocoder: false,
    homeButton: false,
    sceneModePicker: true,
    navigationHelpButton: false,
    animation: false,
    timeline: false,
    fullscreenButton: false,
    infoBox: false,
    selectionIndicator: true,
    shouldAnimate: false,
  })

  viewer.scene.globe.baseColor = Cesium.Color.fromCssColorString('#0a1526')
  viewer.scene.globe.depthTestAgainstTerrain = false
  viewer.scene.globe.showGroundAtmosphere = true
  viewer.scene.fog.enabled = false
  viewer.scene.screenSpaceCameraController.minimumZoomDistance = 150
  viewer.scene.screenSpaceCameraController.maximumZoomDistance = 4.0e7

  // 网格永远垫在最底层：断网、Token 失效或瓦片加载失败时都不会黑屏
  addOfflineGrid(viewer)

  if (!token) {
    onImagery?.('offline')
  } else {
    Cesium.createWorldImageryAsync()
      .then((provider) => {
        // 对比面板会频繁创建/销毁 Viewer，异步影像回来时组件可能已销毁
        if (viewer.isDestroyed()) return
        const layer = viewer.imageryLayers.addImageryProvider(provider)
        onImagery?.('ion')
        let failures = 0
        provider.errorEvent.addEventListener(() => {
          failures += 1
          if (failures >= 3 && !layer.isDestroyed()) {
            layer.show = false
            onImagery?.('offline')
          }
        })
      })
      .catch(() => {
        // 授权或建层失败：网格已在底层，直接判定为离线
        onImagery?.('offline')
      })
  }

  const { lon, lat, height } = config.camera
  viewer.camera.setView({
    destination: Cesium.Cartesian3.fromDegrees(lon, lat - 12, height),
    orientation: {
      heading: 0,
      pitch: Cesium.Math.toRadians(-62),
      roll: 0,
    },
  })
  return viewer
}

export function destroyViewer(viewer: Cesium.Viewer | null): void {
  if (!viewer || viewer.isDestroyed()) return
  viewer.dataSources.removeAll(true)
  viewer.destroy()
}

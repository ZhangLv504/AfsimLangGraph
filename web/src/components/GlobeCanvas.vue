<script setup lang="ts">
import * as Cesium from 'cesium'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { createViewer, destroyViewer } from '@/cesium/viewer'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useUiStore } from '@/stores/ui'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const ui = useUiStore()

const host = ref<HTMLDivElement | null>(null)
const hint = computed(() => {
  if (!catalog.cesium) return '正在初始化地球…'
  if (scene.loading) return '正在加载三维态势…'
  if (!scenario.current) return '从左侧选择历史方案，或提交一条自然语言想定'
  return ''
})

let viewer: Cesium.Viewer | null = null
let handler: Cesium.ScreenSpaceEventHandler | null = null

watch(
  () => catalog.cesium,
  async (config) => {
    if (!config || viewer) return
    await nextTick()
    if (!host.value) return
    viewer = createViewer(host.value, config, (mode) => catalog.setImagery(mode))
    scene.attach(viewer)
    handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas)
    handler.setInputAction(
      (movement: { position: Cesium.Cartesian2 }) => {
        const name = scene.pick(movement.position)
        if (name) {
          ui.rightTab = 'detail'
          ui.rightOpen = true
        }
      },
      Cesium.ScreenSpaceEventType.LEFT_CLICK,
    )
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  handler?.destroy()
  handler = null
  destroyViewer(viewer)
  viewer = null
  scene.detach()
})
</script>

<template>
  <section class="globe">
    <div ref="host" class="canvas"></div>

    <div v-if="hint" class="hint">{{ hint }}</div>

    <div v-if="scenario.current" class="hud">
      <div class="hud-title">{{ scenario.current.title || scenario.current.run_id }}</div>
      <div class="hud-meta">
        <span class="dot" :style="{ background: catalog.statusColor(scenario.current.status) }"></span>
        <span>{{ catalog.statusLabel(scenario.current.status) }}</span>
        <span class="muted">·</span>
        <span class="muted">{{ scenario.current.platform_count }} 平台</span>
        <span class="muted">·</span>
        <span class="muted">{{ Math.round(scene.duration) }} s</span>
      </div>
    </div>

    <div class="credits">Cesium ion · AFSIM 2.9</div>
  </section>
</template>

<style scoped>
.globe {
  position: relative;
  min-width: 0;
  background: radial-gradient(circle at 50% 40%, #0d1a2c, #04070d 70%);
}

.canvas {
  position: absolute;
  inset: 0;
}

.canvas :deep(.cesium-viewer-bottom) {
  opacity: 0.55;
}

.hint {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  padding: 10px 18px;
  border-radius: 10px;
  background: rgba(8, 15, 26, 0.86);
  border: 1px solid var(--border-strong);
  color: var(--muted);
  pointer-events: none;
  z-index: 4;
}

.hud {
  position: absolute;
  left: 14px;
  top: 12px;
  padding: 8px 14px;
  border-radius: 10px;
  background: rgba(8, 15, 26, 0.82);
  border: 1px solid var(--border);
  z-index: 4;
  pointer-events: none;
  backdrop-filter: blur(4px);
}

.hud-title {
  font-weight: 600;
  max-width: 46vw;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hud-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  margin-top: 3px;
}

.credits {
  position: absolute;
  right: 12px;
  bottom: 10px;
  font-size: 10.5px;
  color: rgba(138, 160, 187, 0.6);
  pointer-events: none;
  z-index: 4;
}
</style>

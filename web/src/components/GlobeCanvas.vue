<script setup lang="ts">
import * as Cesium from 'cesium'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { createViewer, destroyViewer } from '@/cesium/viewer'
import SelectedEventsPanel from '@/components/SelectedEventsPanel.vue'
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

    <SelectedEventsPanel />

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

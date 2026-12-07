<script setup lang="ts">
import { computed } from 'vue'
import type { EventItem } from '@/api/types'
import { describeEvent, eventLabel } from '@/utils/eventFormat'
import { displayNameResolver } from '@/utils/platform'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()

const MULTIPLIERS = [0.5, 1, 2, 4, 8]

// 平台显示名解析（机型有中文名时用中文，如歼-10C_1），悬停文案与图例共用
const resolveName = computed(() =>
  displayNameResolver(scenario.current?.platforms ?? []),
)

function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds))
  const mm = String(Math.floor(total / 60)).padStart(2, '0')
  const ss = String(total % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

const progress = computed(() => (scene.duration > 0 ? (scene.currentTime / scene.duration) * 100 : 0))

/** 同一类型同一秒的事件合并成一个刻度，避免时间轴被刷屏。 */
const markers = computed(() => {
  if (!scenario.events.length || scene.duration <= 0) return []
  const seen = new Set<string>()
  const rows: Array<EventItem & { left: number; color: string }> = []
  for (const event of scenario.events) {
    const key = `${event.event_type}-${Math.round(event.sim_time_sec)}`
    if (seen.has(key)) continue
    seen.add(key)
    rows.push({
      ...event,
      left: Math.min(100, Math.max(0, (event.sim_time_sec / scene.duration) * 100)),
      color: catalog.meta?.event_colors?.[event.event_type] ?? '#94a3b8',
    })
  }
  return rows
})

const legend = computed(() => {
  const counts: Record<string, number> = {}
  for (const event of scenario.events) counts[event.event_type] = (counts[event.event_type] ?? 0) + 1
  return Object.entries(counts).map(([type, count]) => ({
    type,
    label: eventLabel(type),
    count,
    color: catalog.meta?.event_colors?.[type] ?? '#94a3b8',
  }))
})

function jump(event: EventItem): void {
  scene.setPlaying(false)
  scene.setTime(event.sim_time_sec)
  if (event.lon !== null && event.lat !== null) {
    scene.focusLocation(event.lon, event.lat, event.alt_m ?? 0)
  }
}

function scrub(value: string): void {
  scene.setTime(Number(value))
}
</script>

<template>
  <footer class="bar">
    <div class="controls">
      <button class="btn" :disabled="!scene.duration" @click="scene.togglePlaying()">
        {{ scene.playing ? '暂停' : '播放' }}
      </button>
      <button class="btn btn-ghost" :disabled="!scene.duration" @click="scene.restart()">
        复位
      </button>
      <span class="time mono">{{ clock(scene.currentTime) }} / {{ clock(scene.duration) }}</span>
      <select
        class="select speed"
        :value="scene.multiplier"
        @change="scene.setMultiplier(Number(($event.target as HTMLSelectElement).value))"
      >
        <option v-for="value in MULTIPLIERS" :key="value" :value="value">×{{ value }}</option>
      </select>
    </div>

    <div class="track">
      <input
        class="range"
        type="range"
        min="0"
        :max="Math.max(scene.duration, 1)"
        step="0.1"
        :value="scene.currentTime"
        :disabled="!scene.duration"
        @input="scrub(($event.target as HTMLInputElement).value)"
      />
      <div class="markers">
        <button
          v-for="(marker, index) in markers"
          :key="index"
          class="marker"
          :style="{ left: `${marker.left}%`, background: marker.color }"
          :title="`${clock(marker.sim_time_sec)} · ${eventLabel(marker.event_type)} · ${describeEvent(marker, resolveName)}`"
          @click="jump(marker)"
        ></button>
        <div class="playhead" :style="{ left: `${progress}%` }"></div>
      </div>
    </div>

    <div class="legend">
      <span v-for="item in legend" :key="item.type" class="legend-item">
        <span class="dot" :style="{ background: item.color }"></span>
        {{ item.label }} {{ item.count }}
      </span>
      <span v-if="!legend.length" class="muted">无事件锚点</span>
    </div>
  </footer>
</template>

<style scoped>
.bar {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr) 300px;
  align-items: center;
  gap: 14px;
  padding: 0 14px;
  border-top: 1px solid var(--border);
  background: linear-gradient(180deg, rgba(9, 16, 27, 0.96), rgba(6, 11, 19, 0.98));
}

.controls {
  display: flex;
  align-items: center;
  gap: 6px;
}

.time {
  font-size: 12px;
  color: #cbd5e1;
  margin-left: 4px;
}

.speed {
  width: 74px;
  padding: 4px 6px;
}

.track {
  position: relative;
  height: 44px;
  display: flex;
  align-items: center;
}

.range {
  width: 100%;
  appearance: none;
  height: 4px;
  border-radius: 2px;
  background: rgba(120, 155, 195, 0.22);
  outline: none;
}

.range::-webkit-slider-thumb {
  appearance: none;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 8px rgba(56, 189, 248, 0.8);
  cursor: pointer;
}

.markers {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 2px;
  height: 14px;
  pointer-events: none;
}

.marker {
  position: absolute;
  bottom: 0;
  width: 6px;
  height: 10px;
  padding: 0;
  border: 0;
  border-radius: 2px;
  transform: translateX(-50%);
  cursor: pointer;
  pointer-events: auto;
  opacity: 0.85;
}

.marker:hover {
  opacity: 1;
  height: 14px;
}

.playhead {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 1px;
  background: rgba(56, 189, 248, 0.55);
  transform: translateX(-50%);
  pointer-events: none;
}

.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 10.5px;
  color: var(--muted);
  justify-content: flex-end;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>

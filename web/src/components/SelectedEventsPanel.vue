<script setup lang="ts">
// 选中平台的事件框：浮在地图角落（红方左下、蓝方右下），列出与选中
// 平台（实例）相关的全部事件，带发生时间；点击任意一条跳到该时刻并聚焦。
import { computed } from 'vue'
import type { EventItem } from '@/api/types'
import { declarationFor, matchesSelectedPlatform } from '@/utils/platform'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()

const declaration = computed(() =>
  declarationFor(scenario.current?.platforms ?? [], scene.selected),
)

// 蓝方装备的事件框放右下角，其余阵营放左下角
const panelSide = computed(() => (declaration.value?.side === 'blue' ? 'right' : 'left'))

const events = computed<EventItem[]>(() => {
  const decl = declaration.value
  if (!decl || !scene.selected) return []
  return scenario.events.filter(
    (event) =>
      matchesSelectedPlatform(event.actor, scene.selected, decl) ||
      matchesSelectedPlatform(event.target, scene.selected, decl),
  )
})

function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds))
  const mm = String(Math.floor(total / 60)).padStart(2, '0')
  const ss = String(total % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

function eventColor(type: string): string {
  return catalog.meta?.event_colors?.[type] ?? '#94a3b8'
}

function detail(event: EventItem): string {
  const text = `${event.actor || '—'} → ${event.target || '—'}`
  const payload = event.payload ?? {}
  const extras: string[] = []
  if (typeof payload['sensor'] === 'string' && payload['sensor']) {
    extras.push(String(payload['sensor']))
  }
  if (typeof payload['weapon'] === 'string' && payload['weapon']) {
    extras.push(String(payload['weapon']))
  }
  if (typeof payload['js_db'] === 'number') {
    extras.push(`J/S ${payload['js_db']}dB`)
  }
  return extras.length ? `${text} · ${extras.join(' · ')}` : text
}

function jump(event: EventItem): void {
  scene.setPlaying(false)
  scene.setTime(event.sim_time_sec)
  if (event.lon !== null && event.lat !== null) {
    scene.focusLocation(event.lon, event.lat, event.alt_m ?? 0)
  }
}
</script>

<template>
  <div
    v-if="declaration && scene.selected"
    class="events-panel"
    :class="panelSide"
  >
    <div class="ep-head">
      <span
        class="dot"
        :style="{ background: catalog.sideColor(declaration.side) }"
      ></span>
      <b class="mono">{{ scene.selected }}</b>
      <span class="muted">{{ events.length }} 条事件</span>
    </div>
    <div class="ep-list">
      <button
        v-for="(event, index) in events"
        :key="`${event.id}-${index}`"
        class="ep-row"
        :title="`跳到 ${clock(event.sim_time_sec)}`"
        @click="jump(event)"
      >
        <span class="time mono">{{ clock(event.sim_time_sec) }}</span>
        <span class="dot" :style="{ background: eventColor(event.event_type) }"></span>
        <span class="etype">{{ event.event_type }}</span>
        <span class="etext">{{ detail(event) }}</span>
      </button>
      <div v-if="!events.length" class="ep-empty muted">
        该平台暂无事件（事件数据取最近 500 条）
      </div>
    </div>
  </div>
</template>

<style scoped>
.events-panel {
  position: absolute;
  bottom: 14px;
  /* 两侧抽屉都展开时画布可能只有三百多px宽，给足可用宽度优先于固定宽 */
  width: min(340px, calc(100% - 28px));
  max-height: 248px;
  display: flex;
  flex-direction: column;
  border-radius: 10px;
  border: 1px solid rgba(148, 163, 184, 0.35);
  background: rgba(8, 15, 26, 0.62);
  backdrop-filter: blur(6px);
  z-index: 6;
  overflow: hidden;
}

.events-panel.left {
  left: 14px;
}

.events-panel.right {
  right: 14px;
}

.ep-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  padding: 7px 10px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.2);
  font-size: 12px;
}

.ep-list {
  overflow-y: auto;
  padding: 4px 6px 6px;
}

.ep-row {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  padding: 3px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text);
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
}

.ep-row:hover {
  background: rgba(120, 155, 195, 0.16);
}

.ep-row .time {
  color: #7dd3fc;
  flex: none;
}

.ep-row .etype {
  flex: none;
  font-weight: 600;
  color: #cbd5e1;
}

.ep-row .etext {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
}

.ep-empty {
  padding: 6px;
  font-size: 11.5px;
}
</style>

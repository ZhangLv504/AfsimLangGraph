<script setup lang="ts">
// 选中装备事件框：红蓝双侧常驻浮框（蓝方右下角，其余阵营左下角）。
// 每侧默认显示当前选中的该方装备事件（选中声明时聚合其全部实例）；
// 点面板上的 × 收起为对应角落的可点击小标记，再点标记展开。
// 选中变化只更新内容、不强制展开——用户手动收起后保持收起。
import { computed, reactive, watch } from 'vue'
import type { EventItem, Platform } from '@/api/types'
import { describeEventForSelected, eventLabelForSelected } from '@/utils/eventFormat'
import {
  declarationFor,
  displayNameResolver,
  matchesSelectedPlatform,
} from '@/utils/platform'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()

type Bucket = 'left' | 'right'
interface SideState {
  /** 该侧当前选中的平台/实例内部名，空串表示该侧还没有选过 */
  name: string
  open: boolean
}

const sides = reactive<Record<Bucket, SideState>>({
  left: { name: '', open: true },
  right: { name: '', open: true },
})

const resolveName = computed(() =>
  displayNameResolver(scenario.current?.platforms ?? []),
)

interface PanelRow {
  event: EventItem
  label: string
  text: string
}

interface Panel {
  bucket: Bucket
  name: string
  displayName: string
  declaration: Platform
  open: boolean
  rows: PanelRow[]
}

function rowsFor(declaration: Platform, selected: string): PanelRow[] {
  const resolve = resolveName.value
  return scenario.events
    .filter(
      (event) =>
        matchesSelectedPlatform(event.actor, selected, declaration) ||
        matchesSelectedPlatform(event.target, selected, declaration),
    )
    .map((event) => ({
      event,
      label: eventLabelForSelected(event, declaration, selected),
      text: describeEventForSelected(event, declaration, selected, resolve),
    }))
}

const panels = computed<Panel[]>(() => {
  const platforms = scenario.current?.platforms ?? []
  const result: Panel[] = []
  for (const bucket of ['left', 'right'] as Bucket[]) {
    const state = sides[bucket]
    if (!state.name) continue
    const declaration = declarationFor(platforms, state.name)
    if (!declaration) continue
    result.push({
      bucket,
      name: state.name,
      displayName: resolveName.value(state.name),
      declaration,
      open: state.open,
      rows: rowsFor(declaration, state.name),
    })
  }
  return result
})

// 任意来源的选中（树/地图拾取/详情表）都只更新对应侧的内容，不强制展开
watch(
  () => scene.selected,
  (selected) => {
    if (!selected) return
    const declaration = declarationFor(scenario.current?.platforms ?? [], selected)
    if (!declaration) return
    const bucket: Bucket = declaration.side === 'blue' ? 'right' : 'left'
    sides[bucket].name = selected
  },
)

// 切方案时两边回到「未选」状态，避免上一方案的装备串到新方案
watch(
  () => scenario.selectedId,
  () => {
    sides.left.name = ''
    sides.left.open = true
    sides.right.name = ''
    sides.right.open = true
  },
)

function setOpen(bucket: Bucket, open: boolean): void {
  sides[bucket].open = open
}

function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds))
  const mm = String(Math.floor(total / 60)).padStart(2, '0')
  const ss = String(total % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

function eventColor(type: string): string {
  return catalog.meta?.event_colors?.[type] ?? '#94a3b8'
}

function sideTitle(panel: Panel): string {
  return panel.displayName === panel.name
    ? panel.displayName
    : `${panel.displayName}（${panel.name}）`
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
  <template v-for="panel in panels" :key="panel.bucket">
    <div v-if="panel.open" class="events-panel" :class="panel.bucket">
      <div class="ep-head">
        <span
          class="dot"
          :style="{ background: catalog.sideColor(panel.declaration.side) }"
        ></span>
        <b class="mono" :title="sideTitle(panel)">{{ panel.displayName }}</b>
        <span class="muted">{{ panel.rows.length }} 条事件</span>
        <button
          class="ep-close"
          title="收起"
          aria-label="收起事件框"
          @click="setOpen(panel.bucket, false)"
        >
          ×
        </button>
      </div>
      <div class="ep-list">
        <button
          v-for="(row, index) in panel.rows"
          :key="`${row.event.id}-${index}`"
          class="ep-row"
          :title="`${clock(row.event.sim_time_sec)} · ${row.label} · ${row.text}`"
          @click="jump(row.event)"
        >
          <span class="time mono">{{ clock(row.event.sim_time_sec) }}</span>
          <span class="dot" :style="{ background: eventColor(row.event.event_type) }"></span>
          <span class="etype">{{ row.label }}</span>
          <span class="etext">{{ row.text }}</span>
        </button>
        <div v-if="!panel.rows.length" class="ep-empty muted">
          该装备暂无事件（事件数据取最近 500 条）
        </div>
      </div>
    </div>

    <button
      v-else
      class="mini-marker"
      :class="panel.bucket"
      :title="sideTitle(panel)"
      @click="setOpen(panel.bucket, true)"
    >
      <span
        class="dot"
        :style="{ background: catalog.sideColor(panel.declaration.side) }"
      ></span>
      <span>{{ catalog.sideLabel(panel.declaration.side) }}事件</span>
      <span class="mini-count">{{ panel.rows.length }}</span>
    </button>
  </template>
</template>

<style scoped>
.events-panel {
  position: absolute;
  bottom: 14px;
  /* 两侧抽屉都展开时画布可能只有三百多px宽，给足可用宽度优先于固定宽 */
  width: min(400px, calc(100% - 28px));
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

/* 收起后的角标：停在面板原来的角落，点击重新展开 */
.mini-marker {
  position: absolute;
  bottom: 14px;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 6px 12px;
  border-radius: 999px;
  border: 1px solid rgba(148, 163, 184, 0.4);
  background: rgba(8, 15, 26, 0.62);
  backdrop-filter: blur(6px);
  color: var(--text);
  font-size: 12px;
  cursor: pointer;
  z-index: 6;
}

.mini-marker.left {
  left: 14px;
}

.mini-marker.right {
  right: 14px;
}

.mini-marker:hover {
  background: rgba(30, 41, 59, 0.8);
}

.mini-count {
  min-width: 20px;
  padding: 0 5px;
  border-radius: 999px;
  background: rgba(56, 189, 248, 0.25);
  color: #bae6fd;
  font-size: 11px;
  text-align: center;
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

.ep-close {
  margin-left: auto;
  padding: 0 4px;
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.ep-close:hover {
  color: var(--text);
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

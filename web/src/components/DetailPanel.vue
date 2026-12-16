<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Platform, PlatformEquipment } from '@/api/types'
import {
  declarationFor,
  displayBaseName,
  displayInstanceName,
  instanceNames,
} from '@/utils/platform'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useTemplatesStore } from '@/stores/templates'
import { useUiStore } from '@/stores/ui'
import { templateDraftFromScenario } from '@/utils/templates'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const templates = useTemplatesStore()
const ui = useUiStore()

const current = computed(() => scenario.current)
const mission = computed(() => {
  const value = current.value?.manifest?.['mission']
  return (value ?? null) as { ok?: boolean; errors?: string[]; summary?: string } | null
})
const degradations = computed(() => {
  const value = current.value?.manifest?.['degradations']
  if (!Array.isArray(value)) return []
  return value.filter(
    (item): item is { code?: string; stage?: string; detail?: string } =>
      Boolean(item && typeof item === 'object'),
  )
})
// 选中可能是实例名（地图拾取/兵力树实例行），详情卡始终按所属声明展示
const selected = computed<Platform | null>(
  () => declarationFor(current.value?.platforms ?? [], scene.selected),
)
const selectedInstance = computed(() =>
  selected.value && scene.selected !== selected.value.name ? scene.selected : '',
)
// 标题显示中文机型号实例名（如歼-10C_3），无中文标签时回退内部名
const displaySelected = computed(() => {
  if (!selected.value) return ''
  return selectedInstance.value
    ? displayInstanceName(selected.value, scene.selected)
    : displayBaseName(selected.value)
})
const waypoints = computed(() => selected.value?.route?.waypoints ?? [])

function equipmentLabel(item: PlatformEquipment | string): string {
  if (typeof item === 'string') return item
  return item.variant ? `${item.family} · ${item.variant}` : item.family
}

function pick(platform: Platform): void {
  // 多实例声明没有同名地图实体，定位到首个实例
  scene.focus(instanceNames(platform)[0] ?? platform.name)
}

function coord(value: number | null, digits = 3): string {
  return value === null || value === undefined ? '—' : value.toFixed(digits)
}

// 标签编辑：输入框与后端逗号串互转，保存后以服务端标签为准刷新（含原地修改 tags 数组）
const tagsDraft = ref('')
watch(
  () => [current.value?.id, (current.value?.tags ?? []).join(',')],
  () => {
    tagsDraft.value = (current.value?.tags ?? []).join(', ')
  },
  { immediate: true },
)

async function saveTags(): Promise<void> {
  const parts = tagsDraft.value.split(/[,，、\s]+/).map((item) => item.trim())
  const tags = [...new Set(parts.filter(Boolean))]
  await scenario.updateTags(tags)
}

// 把当前历史方案的需求原文、模式与格式存为常用模板（供新建想定一键套用）
async function saveAsTemplate(): Promise<void> {
  const detail = current.value
  if (!detail) return
  const suggested = (detail.title || detail.run_id || '我的模板').slice(0, 40)
  const input = window.prompt('保存为常用模板，输入模板名称：', suggested)
  if (input === null) return
  const payload = templateDraftFromScenario(detail, input)
  if (!payload) {
    ui.notify('该方案没有需求原文，无法保存为模板', 'error')
    return
  }
  const saved = await templates.save(payload)
  if (saved) ui.notify(`模板已保存：${saved.name}`)
  else if (templates.error) ui.notify(templates.error, 'error')
}
</script>

<template>
  <div v-if="current" class="panel">
    <div class="overview">
      <div class="cell">
        <span class="k">模式</span>
        <span class="v">{{ catalog.modeLabel(current.mode) }}</span>
      </div>
      <div class="cell">
        <span class="k">格式</span>
        <span class="v">{{ catalog.formatLabel(current.format || current.chain) }}</span>
      </div>
      <div class="cell">
        <span class="k">可交付</span>
        <span class="v" :class="current.deliverable ? 'ok' : 'bad'">
          {{ current.deliverable ? '是' : '否' }}
        </span>
      </div>
      <div class="cell">
        <span class="k">行为层</span>
        <span class="v">{{ catalog.behaviorLayerLabel(current.behavior_layer) }}</span>
      </div>
      <div class="cell">
        <span class="k">时长</span>
        <span class="v">{{ Math.round(current.duration_sec) }} s</span>
      </div>
      <div class="cell">
        <span class="k">平台</span>
        <span class="v">{{ current.platform_count }}</span>
      </div>
      <div class="cell">
        <span class="k">尝试</span>
        <span class="v">{{ current.attempts }}</span>
      </div>
      <div class="cell">
        <span class="k">任务</span>
        <span class="v" :class="current.mission_ok ? 'ok' : 'bad'">
          {{ current.mission_ok ? '成功' : '失败' }}
        </span>
      </div>
    </div>

    <div class="tags-editor">
      <div class="section-title">标签</div>
      <div v-if="current.tags.length" class="tags">
        <span v-for="tag in current.tags" :key="tag" class="chip">{{ tag }}</span>
      </div>
      <div class="tags-row">
        <input
          v-model="tagsDraft"
          class="input"
          placeholder="逗号分隔：空战, 红方"
          @keyup.enter="saveTags"
        />
        <button class="btn" @click="saveTags">保存</button>
      </div>
    </div>

    <div v-if="current.requirement_text" class="requirement">
      <div class="section-title req-head">
        <span>需求原文</span>
        <button class="btn btn-ghost tiny" :disabled="templates.saving" @click="saveAsTemplate">
          存为常用模板
        </button>
      </div>
      <p>{{ current.requirement_text }}</p>
    </div>

    <div v-if="degradations.length" class="degrade">
      <div class="section-title">降级与省略说明（{{ degradations.length }}）</div>
      <p v-for="(item, index) in degradations" :key="index">
        · <span v-if="item.code" class="mono">[{{ item.code }}]</span>
        {{ item.detail || item.stage || '' }}
      </p>
    </div>

    <div v-if="mission?.errors?.length" class="alert">
      <div class="section-title">仿真异常</div>
      <p v-for="(text, index) in mission.errors" :key="index">· {{ text }}</p>
    </div>

    <div class="section-title">平台明细（{{ current.platforms.length }}）</div>
    <table class="table">
      <thead>
        <tr>
          <th>名称</th>
          <th>阵营</th>
          <th>域</th>
          <th>数量</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="platform in current.platforms"
          :key="platform.name"
          :class="{
            active:
              scene.selected === platform.name ||
              declarationFor(current.platforms, scene.selected)?.name === platform.name,
          }"
          @click="pick(platform)"
        >
          <td class="mono">{{ platform.name }}</td>
          <td>
            <span class="dot" :style="{ background: catalog.sideColor(platform.side) }"></span>
            {{ catalog.sideLabel(platform.side) }}
          </td>
          <td>{{ platform.domain }}</td>
          <td>{{ platform.count }}</td>
        </tr>
      </tbody>
    </table>

    <div v-if="selected" class="card">
      <div class="section-title">
        选中平台
        <span class="muted mono" :title="selectedInstance || selected.name">{{ displaySelected }}</span>
      </div>
      <div class="kv"><span>阵营</span><b>{{ catalog.sideLabel(selected.side) }}</b></div>
      <div class="kv"><span>角色</span><b>{{ selected.role || '—' }}</b></div>
      <div class="kv"><span>机型</span><b>{{ selected.model || '—' }}</b></div>
      <div class="kv"><span>军标</span><b>{{ selected.icon_key || selected.role || '—' }}</b></div>
      <div class="kv">
        <span>位置</span>
        <b>{{ coord(selected.lon) }} / {{ coord(selected.lat) }} · {{ coord(selected.alt_m, 0) }} m</b>
      </div>
      <div class="kv"><span>实例</span><b>{{ selected.count }}</b></div>

      <div v-if="selected.equipment.length" class="sub">
        <div class="section-title">装备</div>
        <div class="tags">
          <span v-for="(item, index) in selected.equipment" :key="index" class="chip">
            {{ equipmentLabel(item) }}
          </span>
        </div>
      </div>

      <div v-if="waypoints.length" class="sub">
        <div class="section-title">航路（{{ waypoints.length }} 点）</div>
        <div class="waypoints mono">
          <span v-for="(point, index) in waypoints" :key="index">
            {{ index + 1 }}. {{ coord(point.lon) }} / {{ coord(point.lat) }} ·
            {{ Math.round(point.alt_m) }} m
            <template v-if="point.speed_kts"> · {{ Math.round(point.speed_kts) }} kt</template>
          </span>
        </div>
      </div>

      <div v-if="selected.orbit" class="sub">
        <div class="section-title">轨道</div>
        <div class="kv">
          <span>高度</span><b>{{ String(selected.orbit['orbit_alt_km'] ?? '—') }} km</b>
        </div>
        <div class="kv">
          <span>倾角</span><b>{{ String(selected.orbit['orbit_incl_deg'] ?? '—') }}°</b>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.overview {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}

.cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.k {
  font-size: 10.5px;
  color: var(--muted);
}

.v {
  font-weight: 600;
}

.v.ok {
  color: #86efac;
}

.v.bad {
  color: #fca5a5;
}

.requirement p {
  margin: 0;
  font-size: 12px;
  color: #cbd5e1;
  line-height: 1.6;
}

.req-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.req-head .tiny {
  padding: 0 6px;
  font-size: 11px;
  border: 0;
  white-space: nowrap;
}

.alert {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid rgba(239, 68, 68, 0.4);
  background: rgba(239, 68, 68, 0.08);
}

.alert p {
  margin: 0;
  font-size: 11.5px;
  color: #fca5a5;
}

.degrade {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid rgba(217, 119, 6, 0.45);
  background: rgba(217, 119, 6, 0.1);
}

.degrade p {
  margin: 0;
  font-size: 11.5px;
  color: #fcd34d;
}

.table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.table th {
  text-align: left;
  font-weight: 500;
  font-size: 10.5px;
  color: var(--muted);
  padding: 4px 6px;
  border-bottom: 1px solid var(--border);
}

.table td {
  padding: 4px 6px;
  border-bottom: 1px solid rgba(94, 132, 179, 0.1);
}

.table tbody tr {
  cursor: pointer;
}

.table tbody tr:hover {
  background: rgba(120, 155, 195, 0.08);
}

.table tbody tr.active {
  background: var(--accent-soft);
}

.table .dot {
  display: inline-block;
  margin-right: 4px;
  width: 6px;
  height: 6px;
}

.card {
  padding: 10px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.kv {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 12px;
  padding: 2px 0;
}

.kv span {
  color: var(--muted);
}

.kv b {
  font-weight: 600;
  text-align: right;
  word-break: break-all;
}

.sub {
  margin-top: 10px;
}

.tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.chip {
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: rgba(56, 189, 248, 0.12);
  color: #bae6fd;
  font-size: 11px;
}

.tags-row {
  display: flex;
  gap: 6px;
  margin-top: 6px;
}

.tags-row .input {
  flex: 1;
  min-width: 0;
  height: 28px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.9);
  color: var(--text);
  font-size: 12px;
}

.waypoints {
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: #cbd5e1;
}
</style>

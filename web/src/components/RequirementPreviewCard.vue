<script setup lang="ts">
import { computed } from 'vue'
import type { RequirementPreview } from '@/api/types'

const props = defineProps<{
  preview: RequirementPreview
  stale: boolean
  disabled?: boolean
}>()

const emit = defineEmits<{
  (event: 'confirm'): void
  (event: 'refresh'): void
}>()

const blockingLabel = computed(() => {
  if (props.preview.summary.blocking === 'hard') return '预计硬拦'
  if (props.preview.summary.blocking === 'soft') return '预计软拦（不支持）'
  return '无硬拦项'
})

const markerKindLabel: Record<string, string> = {
  conflict: '冲突',
  default: '默认值',
  missing: '缺失',
  ambiguous: '歧义',
  capability: '能力边界',
}

const capabilityStatusLabel: Record<string, string> = {
  unsupported: '不支持',
  approximated: '近似',
}

const blockingTag: Record<string, string> = {
  hard: '硬拦',
  soft: '软拦',
  none: '提示',
}

function markerClass(severity: string): string {
  if (severity === 'error') return 'err'
  if (severity === 'warning') return 'warn'
  return 'info'
}

function capabilityClass(status: string): string {
  return status === 'unsupported' ? 'err' : 'warn'
}
</script>

<template>
  <section class="card" :class="{ stale }">
    <div class="head">
      <div>
        <strong>需求解析预览</strong>
        <span class="muted sub">只读预览：不调用模型、不写运行目录</span>
      </div>
      <span class="badge" :class="preview.summary.blocking === 'none' ? 'ok' : preview.summary.blocking === 'hard' ? 'err' : 'warn'">
        {{ blockingLabel }}
      </span>
    </div>

    <div class="summary">
      <span class="chip">平台类别 {{ preview.summary.unit_count }}</span>
      <span class="chip">已写数量 {{ preview.summary.declared_count }}</span>
      <span class="chip">阵营 {{ preview.summary.side_count }}</span>
      <span class="chip">
        仿真时长 {{ preview.summary.duration_sec ?? 300 }} s
        <template v-if="preview.summary.duration_is_default">（默认）</template>
      </span>
      <span v-if="preview.summary.has_conflicts" class="chip err-chip">
        含冲突
      </span>
      <span v-if="preview.summary.approximated" class="chip warn-chip">
        近似 {{ preview.summary.approximated }}
      </span>
      <span v-if="preview.summary.unsupported" class="chip err-chip">
        不支持 {{ preview.summary.unsupported }}
      </span>
    </div>

    <div v-if="stale" class="stale-note" role="status">
      需求已修改，当前预览已过期，请重新预览后再确认生成。
    </div>

    <div class="block">
      <div class="section-title">
        识别到的平台
        <span class="muted sub">{{ preview.units.length }}</span>
      </div>
      <p v-if="!preview.units.length" class="muted small">未识别到可部署平台</p>
      <ul v-else class="unit-list">
        <li v-for="(unit, index) in preview.units" :key="index" class="unit">
          <span class="side" :class="unit.side || 'unknown'">{{ unit.side_label }}</span>
          <span class="role">{{ unit.role_label }}</span>
          <span class="count">
            {{ unit.count === null ? '未写数量' : `×${unit.count}` }}
          </span>
          <span v-if="unit.model_word" class="model">{{ unit.model_word }}</span>
          <span class="quote muted">「{{ unit.quote }}」</span>
        </li>
      </ul>
    </div>

    <div class="block">
      <div class="section-title">
        需确认事项
        <span class="muted sub">{{ preview.markers.length }}</span>
      </div>
      <p v-if="!preview.markers.length" class="muted small">未发现歧义、缺失、默认值或冲突。</p>
      <ul v-else class="marker-list">
        <li
          v-for="(marker, index) in preview.markers"
          :key="index"
          class="marker"
          :class="markerClass(marker.severity)"
        >
          <div class="marker-head">
            <span class="badge" :class="markerClass(marker.severity)">
              {{ markerKindLabel[marker.kind] || marker.kind }}
            </span>
            <strong>{{ marker.title }}</strong>
            <span class="mono code">{{ marker.code }}</span>
          </div>
          <div class="detail">{{ marker.detail }}</div>
          <div v-if="marker.quote" class="quote muted">原文：「{{ marker.quote }}」</div>
        </li>
      </ul>
    </div>

    <div class="block">
      <div class="section-title">
        能力边界提示
        <span class="muted sub">{{ preview.capabilities.length }}</span>
      </div>
      <p v-if="!preview.capabilities.length" class="muted small">未命中能力边界项。</p>
      <ul v-else class="marker-list">
        <li
          v-for="(capability, index) in preview.capabilities"
          :key="index"
          class="marker"
          :class="capabilityClass(capability.status)"
        >
          <div class="marker-head">
            <span class="badge" :class="capabilityClass(capability.status)">
              {{ capabilityStatusLabel[capability.status] || capability.status }}
            </span>
            <span v-if="capability.status === 'unsupported'" class="muted small">
              {{ blockingTag[capability.blocking] || capability.blocking }}
            </span>
            <span class="mono code">{{ capability.category }}</span>
          </div>
          <div class="detail">{{ capability.text }}：{{ capability.reason }}</div>
        </li>
      </ul>
    </div>

    <div class="actions">
      <button class="btn btn-primary" :disabled="stale || disabled" @click="emit('confirm')">
        确认并生成
      </button>
      <button class="btn" :disabled="disabled" @click="emit('refresh')">重新预览</button>
    </div>
  </section>
</template>

<style scoped>
.card {
  padding: 10px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: rgba(8, 15, 26, 0.72);
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.card.stale {
  border-color: rgba(245, 158, 11, 0.55);
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.sub {
  font-size: 10.5px;
  font-weight: 400;
  margin-left: 6px;
}

.summary {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.chip.warn-chip {
  color: #fcd34d;
  border-color: rgba(245, 158, 11, 0.45);
}

.chip.err-chip {
  color: #fca5a5;
  border-color: rgba(239, 68, 68, 0.45);
}

.stale-note {
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid rgba(245, 158, 11, 0.4);
  background: rgba(245, 158, 11, 0.1);
  color: #fde68a;
  font-size: 11.5px;
}

.block {
  border-top: 1px dashed var(--border);
  padding-top: 8px;
}

.small {
  font-size: 11.5px;
  margin: 0;
}

.unit-list,
.marker-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.unit {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  padding: 5px 7px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.55);
  font-size: 11.5px;
}

.side {
  padding: 0 6px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 600;
}

.side.red {
  color: #fca5a5;
  background: rgba(239, 68, 68, 0.16);
}

.side.blue {
  color: #93c5fd;
  background: rgba(59, 130, 246, 0.16);
}

.side.green {
  color: #86efac;
  background: rgba(34, 197, 94, 0.16);
}

.side.white {
  color: #e2e8f0;
  background: rgba(226, 232, 240, 0.16);
}

.side.unknown {
  color: var(--muted);
  background: rgba(138, 160, 187, 0.16);
}

.role {
  font-weight: 600;
}

.count {
  color: var(--muted);
}

.model {
  font-size: 10.5px;
  color: #c4b5fd;
}

.quote {
  font-size: 10.5px;
  word-break: break-word;
}

.marker {
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid var(--border);
  border-left-width: 3px;
  background: rgba(9, 16, 27, 0.55);
}

.marker.err {
  border-left-color: var(--danger);
}

.marker.warn {
  border-left-color: var(--warn);
}

.marker.info {
  border-left-color: var(--accent);
}

.marker-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 3px;
}

.code {
  color: var(--muted);
  font-size: 10px;
}

.detail {
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.5;
  word-break: break-word;
}

.badge.ok {
  color: #86efac;
  border-color: rgba(34, 197, 94, 0.45);
  background: rgba(34, 197, 94, 0.12);
}

.badge.err {
  color: #fca5a5;
  border-color: rgba(239, 68, 68, 0.45);
  background: rgba(239, 68, 68, 0.12);
}

.badge.warn {
  color: #fcd34d;
  border-color: rgba(245, 158, 11, 0.45);
  background: rgba(245, 158, 11, 0.12);
}

.badge.info {
  color: #93c5fd;
  border-color: rgba(59, 130, 246, 0.45);
  background: rgba(59, 130, 246, 0.12);
}

.actions {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.actions .btn {
  justify-content: center;
}
</style>

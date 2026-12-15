<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { RunDiagnostics, ScenarioDetail, ScenarioSummary } from '@/api/types'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useUiStore } from '@/stores/ui'
import {
  compareScenarioResults,
  type CheckDirection,
  type CheckState,
} from '@/utils/resultCompare'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const ui = useUiStore()

const dialog = ref<HTMLDialogElement>()
const leftId = ref<number | null>(null)
const rightId = ref<number | null>(null)
const left = ref<ScenarioDetail | null>(null)
const right = ref<ScenarioDetail | null>(null)
const leftDiagnostics = ref<RunDiagnostics | null>(null)
const rightDiagnostics = ref<RunDiagnostics | null>(null)
const loading = ref(false)
const error = ref('')
let requestSeq = 0

const options = computed<ScenarioSummary[]>(() => {
  const map = new Map<number, ScenarioSummary>()
  for (const item of scenario.items) map.set(item.id, item)
  if (scenario.current) map.set(scenario.current.id, scenario.current)
  if (left.value) map.set(left.value.id, left.value)
  if (right.value) map.set(right.value.id, right.value)
  return [...map.values()]
})

const comparison = computed(() =>
  left.value && right.value
    ? compareScenarioResults(
        left.value,
        right.value,
        leftDiagnostics.value,
        rightDiagnostics.value,
      )
    : null,
)

const localizedOverview = computed(() => {
  const rows = comparison.value?.overview ?? []
  return rows.map((row) => {
    if (row.label === '状态') {
      return { ...row, left: catalog.statusLabel(row.left), right: catalog.statusLabel(row.right) }
    }
    if (row.label === '模式') {
      return { ...row, left: catalog.modeLabel(row.left), right: catalog.modeLabel(row.right) }
    }
    if (row.label === '格式') {
      return { ...row, left: catalog.formatLabel(row.left), right: catalog.formatLabel(row.right) }
    }
    if (row.label === '行为层') {
      return {
        ...row,
        left: catalog.behaviorLayerLabel(row.left),
        right: catalog.behaviorLayerLabel(row.right),
      }
    }
    return row
  })
})

const checkCounts = computed(() => {
  const rows = comparison.value?.checks.changes ?? []
  return {
    fixed: rows.filter((item) => item.direction === 'fixed').length,
    regressed: rows.filter((item) => item.direction === 'regressed').length,
    added: rows.filter((item) => item.direction === 'added').length,
    removed: rows.filter((item) => item.direction === 'removed').length,
  }
})

const directionLabels: Record<CheckDirection, string> = {
  fixed: '已修复',
  regressed: '回归',
  added: '新增检查项',
  removed: '移除检查项',
}

function stateLabel(state: CheckState): string {
  if (state === 'passed') return '通过'
  if (state === 'failed') return '未通过'
  return '缺失'
}

function directionClass(direction: CheckDirection): string {
  if (direction === 'regressed') return 'bad'
  if (direction === 'fixed') return 'ok'
  return 'warn'
}

function resetResult(): void {
  left.value = null
  right.value = null
  leftDiagnostics.value = null
  rightDiagnostics.value = null
}

async function load(): Promise<void> {
  const a = leftId.value
  const b = rightId.value
  error.value = ''
  if (a === null || b === null) {
    resetResult()
    error.value = '请选择两个方案进行对比'
    return
  }
  if (a === b) {
    resetResult()
    error.value = '请选择两个不同方案进行对比'
    return
  }
  const seq = ++requestSeq
  loading.value = true
  resetResult()
  try {
    const [leftDetail, rightDetail] = await Promise.all([
      api.getScenario(a),
      api.getScenario(b),
    ])
    if (seq !== requestSeq) return
    left.value = leftDetail
    right.value = rightDetail
    const [leftDiag, rightDiag] = await Promise.all([
      api.scenarioDiagnostics(a).catch(() => null),
      api.scenarioDiagnostics(b).catch(() => null),
    ])
    if (seq !== requestSeq) return
    leftDiagnostics.value = leftDiag
    rightDiagnostics.value = rightDiag
  } catch (cause) {
    if (seq !== requestSeq) return
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function open(initialLeft?: number | null, initialRight?: number | null): void {
  const list = options.value
  leftId.value = initialLeft ?? scenario.selectedId ?? list[0]?.id ?? null
  const fallbackRight = list.find((item) => item.id !== leftId.value)?.id ?? null
  rightId.value = initialRight ?? ui.compareId ?? fallbackRight
  if (rightId.value === leftId.value) {
    rightId.value = fallbackRight
  }
  dialog.value?.showModal()
  void load()
}

function swap(): void {
  const currentLeft = leftId.value
  leftId.value = rightId.value
  rightId.value = currentLeft
  void load()
}

defineExpose({ open, load })
</script>

<template>
  <dialog ref="dialog" class="compare-dialog" aria-labelledby="compare-heading">
    <div class="frame">
      <header class="head">
        <div>
          <h2 id="compare-heading">运行结果对比</h2>
          <p class="notice">只读对比两个历史方案的摘要、检查项、告警、降级与平台构成，不改动任何数据。</p>
        </div>
        <div class="head-actions">
          <button class="btn btn-ghost" :disabled="loading" @click="load">
            {{ loading ? '对比中…' : '刷新' }}
          </button>
          <button class="btn btn-ghost" @click="dialog?.close()">✕</button>
        </div>
      </header>

      <div class="pickers">
        <label class="field">
          <span>方案 A</span>
          <select
            class="select"
            :value="leftId ?? ''"
            @change="leftId = Number(($event.target as HTMLSelectElement).value) || null; load()"
          >
            <option value="" disabled>选择方案…</option>
            <option v-for="item in options" :key="item.id" :value="item.id">
              {{ item.title || item.run_id }} · {{ item.run_id }}
            </option>
          </select>
        </label>
        <button class="btn btn-ghost swap" title="交换 A / B" @click="swap">⇄</button>
        <label class="field">
          <span>方案 B</span>
          <select
            class="select"
            :value="rightId ?? ''"
            @change="rightId = Number(($event.target as HTMLSelectElement).value) || null; load()"
          >
            <option value="" disabled>选择方案…</option>
            <option v-for="item in options" :key="item.id" :value="item.id">
              {{ item.title || item.run_id }} · {{ item.run_id }}
            </option>
          </select>
        </label>
      </div>

      <div class="body scroll">
        <div v-if="error" class="banner bad">{{ error }}</div>
        <div v-else-if="loading && !comparison" class="empty">正在加载两个方案的结果…</div>

        <template v-else-if="comparison && left && right">
          <div class="pair-head">
            <div>
              <span class="tag">A</span>
              <strong>{{ left.title || left.run_id }}</strong>
              <span class="mono muted">{{ left.run_id }}</span>
            </div>
            <div>
              <span class="tag">B</span>
              <strong>{{ right.title || right.run_id }}</strong>
              <span class="mono muted">{{ right.run_id }}</span>
            </div>
          </div>

          <div v-if="comparison.requirementChanged" class="banner warn">
            两个方案的需求原文不同，结果差异可能来自输入变化，而非版本或配置变化。
          </div>

          <section class="section">
            <h3>摘要对比</h3>
            <table class="tbl">
              <thead>
                <tr><th>指标</th><th>方案 A</th><th>方案 B</th></tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in localizedOverview"
                  :key="row.label"
                  :class="{ changed: row.changed }"
                >
                  <td>{{ row.label }}</td>
                  <td>{{ row.left }}</td>
                  <td>{{ row.right }}</td>
                </tr>
              </tbody>
            </table>
          </section>

          <section class="section">
            <h3>
              验收检查对比
              <span class="muted small">
                共 {{ comparison.checks.total }} 项 · 已修复 {{ checkCounts.fixed }} ·
                回归 {{ checkCounts.regressed }} · 新增/移除 {{ checkCounts.added }}/{{ checkCounts.removed }}
              </span>
            </h3>
            <p
              v-if="
                !comparison.checks.changes.length &&
                !comparison.checks.sameFailed.length
              "
              class="muted small"
            >
              检查项结果完全一致。
            </p>
            <ul v-if="comparison.checks.changes.length" class="list">
              <li v-for="item in comparison.checks.changes" :key="item.name" class="item">
                <div class="item-head">
                  <span class="badge" :class="directionClass(item.direction)">
                    {{ directionLabels[item.direction] }}
                  </span>
                  <strong>{{ item.name }}</strong>
                  <span class="muted small">
                    A：{{ stateLabel(item.left) }} → B：{{ stateLabel(item.right) }}
                  </span>
                </div>
                <div v-if="item.leftDetail || item.rightDetail" class="detail">
                  <span>A：{{ item.leftDetail || '—' }}</span>
                  <span>B：{{ item.rightDetail || '—' }}</span>
                </div>
              </li>
            </ul>
            <div v-if="comparison.checks.sameFailed.length" class="sub-block">
              <div class="sub-title">两侧均未通过（{{ comparison.checks.sameFailed.length }}）</div>
              <ul class="list">
                <li v-for="item in comparison.checks.sameFailed" :key="item.name" class="item">
                  <div class="item-head">
                    <span class="badge bad">未通过</span>
                    <strong>{{ item.name }}</strong>
                  </div>
                  <div class="detail">
                    <span>A：{{ item.leftDetail || '—' }}</span>
                    <span>B：{{ item.rightDetail || '—' }}</span>
                  </div>
                </li>
              </ul>
            </div>
          </section>

          <section class="section">
            <h3>
              告警对比
              <span class="muted small">
                A {{ comparison.warnings.left.length }} 条 · B {{ comparison.warnings.right.length }} 条
              </span>
            </h3>
            <p
              v-if="!comparison.warnings.left.length && !comparison.warnings.right.length"
              class="muted small"
            >
              两侧均无告警。
            </p>
            <template v-else>
              <div v-if="comparison.warnings.added.length" class="diff-row">
                <span class="badge warn">B 新增</span>
                <span v-for="item in comparison.warnings.added" :key="item" class="chip">
                  {{ item }}
                </span>
              </div>
              <div v-if="comparison.warnings.removed.length" class="diff-row">
                <span class="badge ok">A 独有</span>
                <span v-for="item in comparison.warnings.removed" :key="item" class="chip">
                  {{ item }}
                </span>
              </div>
              <div v-if="comparison.warnings.common.length" class="diff-row muted">
                <span class="badge">共同</span>
                <span v-for="item in comparison.warnings.common" :key="item" class="chip">
                  {{ item }}
                </span>
              </div>
            </template>
          </section>

          <section class="section">
            <h3>
              降级码对比
              <span class="muted small">
                A {{ comparison.degradations.left.length }} 个 · B {{ comparison.degradations.right.length }} 个
              </span>
            </h3>
            <p
              v-if="
                !comparison.degradations.left.length &&
                !comparison.degradations.right.length
              "
              class="muted small"
            >
              两侧均无降级。
            </p>
            <template v-else>
              <div v-if="comparison.degradations.added.length" class="diff-row">
                <span class="badge warn">B 新增</span>
                <span v-for="item in comparison.degradations.added" :key="item" class="chip">
                  {{ item }}
                </span>
              </div>
              <div v-if="comparison.degradations.removed.length" class="diff-row">
                <span class="badge ok">A 独有</span>
                <span v-for="item in comparison.degradations.removed" :key="item" class="chip">
                  {{ item }}
                </span>
              </div>
              <div v-if="comparison.degradations.common.length" class="diff-row muted">
                <span class="badge">共同</span>
                <span v-for="item in comparison.degradations.common" :key="item" class="chip">
                  {{ item }}
                </span>
              </div>
            </template>
          </section>

          <section class="section">
            <h3>
              平台构成对比
              <span class="muted small">
                A {{ comparison.platforms.totalLeft }} 个实例 · B {{ comparison.platforms.totalRight }} 个实例
              </span>
            </h3>
            <p v-if="!comparison.platforms.changes.length" class="muted small">
              平台构成一致。
            </p>
            <table v-else class="tbl">
              <thead>
                <tr>
                  <th>阵营</th>
                  <th>角色</th>
                  <th>方案 A</th>
                  <th>方案 B</th>
                  <th>差值</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in comparison.platforms.changes" :key="row.key">
                  <td>{{ catalog.sideLabel(row.side) }}</td>
                  <td>{{ row.role }}</td>
                  <td>{{ row.left }}</td>
                  <td>{{ row.right }}</td>
                  <td :class="row.delta > 0 ? 'plus' : 'minus'">
                    {{ row.delta > 0 ? '+' : '' }}{{ row.delta }}
                  </td>
                </tr>
              </tbody>
            </table>
          </section>
        </template>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.compare-dialog {
  width: min(980px, 94vw);
  max-height: 88vh;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: #0b1422;
  color: var(--text);
}

.compare-dialog::backdrop {
  background: rgba(2, 6, 14, 0.72);
}

.frame {
  display: flex;
  flex-direction: column;
  max-height: 88vh;
}

.head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
}

.head h2 {
  margin: 0;
  font-size: 15px;
}

.notice {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: var(--muted);
}

.head-actions {
  display: flex;
  gap: 6px;
}

.pickers {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: end;
  gap: 10px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--border);
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11px;
  color: var(--muted);
}

.swap {
  height: 32px;
  width: 32px;
  justify-content: center;
  padding: 0;
}

.body {
  padding: 12px 16px 16px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.banner {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  font-size: 12px;
}

.banner.bad {
  border-color: rgba(239, 68, 68, 0.45);
  background: rgba(239, 68, 68, 0.1);
  color: #fca5a5;
}

.banner.warn {
  border-color: rgba(245, 158, 11, 0.45);
  background: rgba(245, 158, 11, 0.1);
  color: #fde68a;
}

.pair-head {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.pair-head > div {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  padding: 7px 9px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.tag {
  padding: 0 6px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 700;
  color: #04121f;
  background: var(--accent);
}

.section h3 {
  margin: 0 0 7px;
  font-size: 12px;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}

.small {
  font-size: 11px;
  font-weight: 400;
}

.tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.tbl th {
  text-align: left;
  font-weight: 500;
  font-size: 10.5px;
  color: var(--muted);
  padding: 5px 7px;
  border-bottom: 1px solid var(--border);
}

.tbl td {
  padding: 5px 7px;
  border-bottom: 1px solid rgba(94, 132, 179, 0.12);
  vertical-align: top;
  word-break: break-word;
}

.tbl tr.changed td {
  background: rgba(56, 189, 248, 0.08);
  color: #e0f2fe;
}

.tbl tr.changed td:first-child {
  color: var(--accent);
  font-weight: 600;
}

.tbl td.plus {
  color: #fca5a5;
}

.tbl td.minus {
  color: #93c5fd;
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.item {
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.55);
}

.item-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.detail {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--muted);
  word-break: break-word;
}

.sub-block {
  margin-top: 8px;
}

.sub-title {
  font-size: 11px;
  color: var(--muted);
  margin-bottom: 5px;
}

.diff-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  margin-bottom: 5px;
}

.badge.ok {
  color: #86efac;
  border-color: rgba(34, 197, 94, 0.45);
  background: rgba(34, 197, 94, 0.12);
}

.badge.bad {
  color: #fca5a5;
  border-color: rgba(239, 68, 68, 0.45);
  background: rgba(239, 68, 68, 0.12);
}

.badge.warn {
  color: #fcd34d;
  border-color: rgba(245, 158, 11, 0.45);
  background: rgba(245, 158, 11, 0.12);
}
</style>

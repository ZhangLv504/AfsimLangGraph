<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { RunDiagnostics } from '@/api/types'
import { useScenarioStore } from '@/stores/scenario'
import {
  formatFourState,
  formatLatencyMs,
  formatModelStageLine,
} from '@/utils/diagnosticsFormat'

const scenario = useScenarioStore()

const checks = computed(() => scenario.current?.checks ?? [])
const passed = computed(() => checks.value.filter((item) => item.ok).length)
const failed = computed(() => checks.value.length - passed.value)

const diagnostics = ref<RunDiagnostics | null>(null)
watch(
  () => scenario.current?.id,
  async (id) => {
    diagnostics.value = null
    if (!id || typeof window === 'undefined') return
    try {
      const data = await api.scenarioDiagnostics(id)
      if (scenario.current?.id === id) diagnostics.value = data
    } catch {
      /* 诊断面板为只读辅助视图，拉取失败不阻断验收检查展示 */
    }
  },
  { immediate: true },
)

function tone(ok: boolean, severity: string): string {
  if (ok) return 'ok'
  return severity === 'warning' ? 'warn' : 'bad'
}
</script>

<template>
  <div class="panel">
    <div v-if="diagnostics" class="diag-card">
      <div class="diag-head">
        <strong>运行诊断</strong>
        <span class="muted">{{ formatFourState(diagnostics) }}</span>
      </div>
      <div v-if="diagnostics.fail_reason" class="diag-reason">
        {{ diagnostics.fail_reason }}
      </div>
      <div
        v-if="
          diagnostics.recovery_classification &&
          diagnostics.recovery_classification !== 'healthy' &&
          diagnostics.recovery_diagnostic
        "
        class="diag-warn"
      >
        {{ diagnostics.recovery_diagnostic }}
      </div>
      <div class="diag-meta">
        <span>排队 {{ formatLatencyMs(diagnostics.timing.queue_ms) }}</span>
        <span>执行 {{ formatLatencyMs(diagnostics.timing.exec_ms) }}</span>
        <span>入库 {{ formatLatencyMs(diagnostics.timing.save_ms) }}</span>
      </div>
      <div v-if="diagnostics.model_calls.available" class="diag-models">
        <div class="muted">
          模型调用 {{ diagnostics.model_calls.total_calls }} 次（失败 {{ diagnostics.model_calls.failed_calls }}，耗时 {{ diagnostics.model_calls.total_elapsed_sec.toFixed(2) }}s）
        </div>
        <div v-for="st in diagnostics.model_calls.by_stage" :key="st.stage" class="diag-stage">
          {{ formatModelStageLine(st) }}
        </div>
      </div>
    </div>

    <div class="stats">
      <div class="stat"><b class="ok">{{ passed }}</b><span>通过</span></div>
      <div class="stat"><b :class="failed ? 'bad' : ''">{{ failed }}</b><span>未通过</span></div>
      <div class="stat"><b>{{ checks.length }}</b><span>总计</span></div>
    </div>

    <ul class="list">
      <li v-for="(item, index) in checks" :key="index" class="row" :class="tone(item.ok, item.severity)">
        <span class="mark">{{ item.ok ? '✓' : item.severity === 'warning' ? '!' : '✕' }}</span>
        <div class="content">
          <div class="name">{{ item.name }}</div>
          <div v-if="item.detail" class="detail">{{ item.detail }}</div>
        </div>
      </li>
    </ul>

    <div v-if="!checks.length" class="empty">该方案没有检查项记录</div>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.stats {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}

.stat {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 8px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.stat b {
  font-size: 16px;
}

.stat b.ok {
  color: #86efac;
}

.stat b.bad {
  color: #fca5a5;
}

.stat span {
  font-size: 10.5px;
  color: var(--muted);
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.row {
  display: flex;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.55);
}

.row.ok {
  border-left: 3px solid var(--green);
}

.row.warn {
  border-left: 3px solid var(--warn);
}

.row.bad {
  border-left: 3px solid var(--danger);
}

.mark {
  width: 14px;
  text-align: center;
  font-weight: 700;
}

.row.ok .mark {
  color: #86efac;
}

.row.warn .mark {
  color: #fcd34d;
}

.row.bad .mark {
  color: #fca5a5;
}

.content {
  min-width: 0;
}

.name {
  font-size: 12px;
  font-weight: 600;
}

.detail {
  font-size: 11px;
  color: var(--muted);
  word-break: break-all;
  margin-top: 2px;
}

.diag-card {
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.72);
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 11.5px;
}

.diag-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
}

.diag-reason {
  color: #fca5a5;
  word-break: break-word;
}

.diag-warn {
  color: #fde68a;
  word-break: break-word;
}

.diag-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  color: var(--muted);
}

.diag-models {
  border-top: 1px solid var(--border);
  padding-top: 4px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.diag-stage {
  font-size: 11px;
  color: var(--text);
}
</style>

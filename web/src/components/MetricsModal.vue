<script setup lang="ts">
import { ref } from 'vue'
import { api } from '@/api/client'
import type { MetricsBaseline } from '@/api/types'
import { formatLatencyMs, formatStartupKind } from '@/utils/diagnosticsFormat'

const dialog = ref<HTMLDialogElement>()
const loading = ref(false)
const error = ref('')
const report = ref<MetricsBaseline | null>(null)

async function refresh(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    report.value = await api.metricsBaseline({ limit: 200 })
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
}

function open(): void {
  dialog.value?.showModal()
  void refresh()
}

defineExpose({ open, refresh })
</script>

<template>
  <dialog ref="dialog" class="metrics-dialog" aria-labelledby="metrics-heading">
    <div class="frame">
      <header class="head">
        <div>
          <h2 id="metrics-heading">M4.3 本机指标基线</h2>
          <p v-if="report" class="notice">{{ report.measurement_notice }}</p>
        </div>
        <div class="head-actions">
          <button class="btn btn-ghost" :disabled="loading" @click="refresh">
            {{ loading ? '刷新中…' : '刷新' }}
          </button>
          <button class="btn btn-ghost" @click="dialog?.close()">✕</button>
        </div>
      </header>

      <div class="body scroll">
        <div v-if="error" class="banner bad">{{ error }}</div>
        <div v-else-if="loading && !report" class="empty">正在统计本地运行目录与任务基线…</div>

        <template v-else-if="report">
          <div class="banner" :class="report.db_available ? 'ok' : 'warn'">
            数据库口径：{{ report.db_available ? '已连接持久层' : report.db_message }}
            · 样本运行数 {{ report.overall.total_runs }}（已结束预期出报告 {{ report.overall.finished_expected_runs }}，缺耗时 {{ report.overall.missing_timing_runs }}）
          </div>

          <section class="grid">
            <article class="card">
              <h3>排队耗时</h3>
              <div class="val">{{ report.overall.queue_ms.display }}</div>
              <div class="sub">
                样本 {{ report.overall.queue_ms.samples }} · 缺失 {{ report.overall.queue_ms.missing }}
                <template v-if="report.overall.queue_ms.p99_ms != null">
                  · p99 {{ formatLatencyMs(report.overall.queue_ms.p99_ms) }}
                </template>
              </div>
            </article>

            <article class="card">
              <h3>执行耗时</h3>
              <div class="val">{{ report.overall.exec_ms.display }}</div>
              <div class="sub">
                样本 {{ report.overall.exec_ms.samples }} · 缺失 {{ report.overall.exec_ms.missing }}
                <template v-if="report.overall.exec_ms.p99_ms != null">
                  · p99 {{ formatLatencyMs(report.overall.exec_ms.p99_ms) }}
                </template>
              </div>
            </article>

            <article class="card">
              <h3>入库耗时</h3>
              <div class="val">{{ report.overall.save_ms.display }}</div>
              <div class="sub">
                样本 {{ report.overall.save_ms.samples }} · 缺失 {{ report.overall.save_ms.missing }}
              </div>
            </article>

            <article class="card">
              <h3>完整报告率</h3>
              <div class="val">{{ report.overall.complete_report_rate.display }}</div>
              <div class="sub">
                失败/缺失 {{ report.overall.complete_report_rate.failed }}
              </div>
            </article>

            <article class="card">
              <h3>可交付比例</h3>
              <div class="val">{{ report.overall.deliverable.display }}</div>
              <div class="sub">
                passed {{ report.overall.deliverable.passed }} · degraded {{ report.overall.deliverable.degraded }} ·
                failed {{ report.overall.deliverable.failed }} · unsupported {{ report.overall.deliverable.unsupported }}
              </div>
            </article>

            <article class="card">
              <h3>入库失败率</h3>
              <div class="val">{{ report.overall.db_save.display }}</div>
              <div class="sub">
                发起 {{ report.overall.db_save.attempted }} · 失败 {{ report.overall.db_save.failed }} ·
                禁用 {{ report.overall.db_save.disabled }} · 补录重试 {{ report.overall.db_save.retried }}
              </div>
            </article>

            <article class="card">
              <h3>重复运行冲突数</h3>
              <div class="val" :class="{ bad: report.overall.duplicate_conflicts.conflict_count > 0 }">
                {{ report.overall.duplicate_conflicts.conflict_count }}
              </div>
              <div class="sub">
                已核对运行 {{ report.overall.duplicate_conflicts.checked_runs }}（目标为 0）
              </div>
            </article>

            <article class="card">
              <h3>历史兼容率</h3>
              <div class="val">{{ report.legacy_compat.display }}</div>
              <div class="sub">
                夹具 {{ report.legacy_compat.supported_total }} · 失败 {{ report.legacy_compat.failed_count }}
                · 缺失 {{ report.legacy_compat.missing_count }}
              </div>
            </article>
          </section>

          <section v-if="report.overall.latency_slices.length" class="section">
            <h4>冷/热启动与并发切片</h4>
            <table class="tbl">
              <thead>
                <tr>
                  <th>启动类型</th>
                  <th>并发度</th>
                  <th>排队耗时</th>
                  <th>执行耗时</th>
                  <th>入库耗时</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(s, idx) in report.overall.latency_slices"
                  :key="idx"
                >
                  <td>{{ formatStartupKind(s.startup_kind) }}</td>
                  <td>{{ s.concurrency ?? '未知' }}</td>
                  <td>{{ s.queue_ms.display }}</td>
                  <td>{{ s.exec_ms.display }}</td>
                  <td>{{ s.save_ms.display }}</td>
                </tr>
              </tbody>
            </table>
          </section>

          <section v-if="report.groups.length" class="section">
            <h4>分组基线对比（代码提交 / 配置摘要 / 模型 / 数据集版本）</h4>
            <table class="tbl">
              <thead>
                <tr>
                  <th>提交</th>
                  <th>配置摘要</th>
                  <th>模型</th>
                  <th>数据集</th>
                  <th>运行数</th>
                  <th>完整率</th>
                  <th>可交付</th>
                  <th>执行耗时</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(g, idx) in report.groups" :key="idx">
                  <td class="mono">{{ g.group.code_commit }}</td>
                  <td class="mono">{{ g.group.config_digest }}</td>
                  <td class="mono">{{ g.group.model_id }}</td>
                  <td class="mono">{{ g.group.dataset_version }}</td>
                  <td>{{ g.total_runs }}</td>
                  <td>{{ g.complete_report_rate.display }}</td>
                  <td>{{ g.deliverable.display }}</td>
                  <td>{{ g.exec_ms.display }}</td>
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
.metrics-dialog {
  width: min(980px, 94vw);
  max-height: 86vh;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: #0b1422;
  color: var(--text);
}
.metrics-dialog::backdrop {
  background: rgba(2, 6, 14, 0.72);
}
.frame {
  display: flex;
  flex-direction: column;
  max-height: 86vh;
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
.body {
  padding: 14px 16px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.banner {
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12px;
  border: 1px solid var(--border);
  background: rgba(15, 25, 42, 0.7);
}
.banner.warn {
  border-color: rgba(251, 191, 36, 0.45);
  color: #fde68a;
}
.banner.bad {
  border-color: rgba(248, 113, 113, 0.5);
  color: #fca5a5;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 8px;
}
.card {
  padding: 10px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.75);
}
.card h3 {
  margin: 0 0 4px;
  font-size: 12px;
  color: var(--muted);
  font-weight: 500;
}
.card .val {
  font-size: 14px;
  font-weight: 600;
}
.card .val.bad {
  color: #fca5a5;
}
.card .sub {
  margin-top: 4px;
  font-size: 11px;
  color: var(--muted);
}
.section h4 {
  margin: 0 0 8px;
  font-size: 12.5px;
}
.tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 11.5px;
}
.tbl th,
.tbl td {
  text-align: left;
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
}
.tbl th {
  color: var(--muted);
  font-weight: 500;
}
.empty {
  padding: 24px;
  text-align: center;
  color: var(--muted);
}
</style>

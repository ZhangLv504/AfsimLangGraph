<script setup lang="ts">
import { computed, ref } from 'vue'
import { useCatalogStore } from '@/stores/catalog'
import {
  envCheckSummary,
  envConfigRows,
  envStatusClass,
  envStatusLabel,
} from '@/utils/envDiagnostics'

const catalog = useCatalogStore()
const dialog = ref<HTMLDialogElement>()
const report = computed(() => catalog.envReport)
const counts = computed(() => envCheckSummary(report.value?.checks ?? []))
const configRows = computed(() =>
  envConfigRows(report.value?.config as unknown as Record<string, unknown> | undefined),
)

function open(): void {
  if (dialog.value && !dialog.value.open) dialog.value.showModal()
  void catalog.loadEnvDiagnostics()
}

function refresh(): void {
  void catalog.loadEnvDiagnostics()
}

defineExpose({ open, refresh })
</script>

<template>
  <dialog ref="dialog" class="env-dialog" aria-labelledby="env-heading">
    <div class="frame">
      <header class="head">
        <div>
          <h2 id="env-heading">环境诊断</h2>
          <p class="notice">
            只读检查 Python / 前端产物 / AFSIM / 模型服务 / 运行目录 / 资产语料 / 数据库；配置摘要已脱敏
          </p>
        </div>
        <div class="head-actions">
          <button class="btn btn-ghost" :disabled="catalog.envLoading" @click="refresh">
            {{ catalog.envLoading ? '检测中…' : '重新检测' }}
          </button>
          <button class="btn btn-ghost" @click="dialog?.close()">✕</button>
        </div>
      </header>

      <div class="body scroll">
        <div v-if="catalog.envError" class="banner bad">{{ catalog.envError }}</div>
        <div v-else-if="catalog.envLoading && !report" class="empty">正在检查本机运行环境…</div>

        <template v-else-if="report">
          <div class="banner" :class="envStatusClass(report.status)">
            <strong>{{ envStatusLabel(report.status) }}</strong>
            · {{ report.summary }}
            <div class="sub">
              {{ counts.text }} · 生成于 {{ report.generated_at }}
              <template v-if="report.version"> · 版本 {{ report.version }}</template>
            </div>
          </div>

          <section class="checks">
            <article
              v-for="item in report.checks"
              :key="item.key"
              class="check-item"
              :class="envStatusClass(item.status)"
            >
              <div class="check-head">
                <span class="badge" :class="envStatusClass(item.status)">
                  {{ envStatusLabel(item.status) }}
                </span>
                <strong class="check-label">{{ item.label }}</strong>
                <span class="check-key mono">{{ item.key }}</span>
              </div>
              <div class="check-summary">{{ item.summary }}</div>
              <div v-if="item.detail" class="check-detail">{{ item.detail }}</div>
              <div v-if="item.advice" class="check-advice">建议：{{ item.advice }}</div>
            </article>
          </section>

          <section class="section">
            <h4>配置摘要（脱敏，不含数据库密码 / DSN 凭据 / Cesium Token）</h4>
            <table class="tbl">
              <thead>
                <tr>
                  <th>配置项</th>
                  <th>值</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in configRows" :key="row.key">
                  <td>{{ row.label }}</td>
                  <td class="mono">{{ row.value }}</td>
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
.env-dialog {
  width: min(860px, 94vw);
  max-height: 86vh;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: #0b1422;
  color: var(--text);
}
.env-dialog::backdrop {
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
  flex: none;
}
.body {
  padding: 14px 16px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.banner {
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12px;
  border: 1px solid var(--border);
  background: rgba(15, 25, 42, 0.7);
}
.banner.ok {
  border-color: rgba(34, 197, 94, 0.45);
  color: #86efac;
}
.banner.warn {
  border-color: rgba(251, 191, 36, 0.45);
  color: #fde68a;
}
.banner.bad {
  border-color: rgba(248, 113, 113, 0.5);
  color: #fca5a5;
}
.banner .sub {
  margin-top: 3px;
  font-size: 11px;
  color: var(--muted);
}
.checks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.check-item {
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.75);
  border-left-width: 3px;
}
.check-item.ok {
  border-left-color: var(--green);
}
.check-item.warn {
  border-left-color: var(--warn);
}
.check-item.bad {
  border-left-color: var(--red, #f87171);
}
.check-head {
  display: flex;
  align-items: center;
  gap: 6px;
}
.badge {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  flex: none;
}
.badge.ok {
  background: rgba(34, 197, 94, 0.18);
  color: #86efac;
}
.badge.warn {
  background: rgba(245, 158, 11, 0.2);
  color: #fde68a;
}
.badge.bad {
  background: rgba(248, 113, 113, 0.2);
  color: #fca5a5;
}
.check-label {
  font-size: 12.5px;
}
.check-key {
  margin-left: auto;
  font-size: 10.5px;
  color: var(--muted);
}
.check-summary {
  margin-top: 4px;
  font-size: 12px;
}
.check-detail {
  margin-top: 2px;
  font-size: 11px;
  color: var(--muted);
  word-break: break-all;
}
.check-advice {
  margin-top: 4px;
  font-size: 11.5px;
  color: #fcd34d;
  line-height: 1.5;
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
  padding: 5px 8px;
  border-bottom: 1px solid var(--border);
  word-break: break-all;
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
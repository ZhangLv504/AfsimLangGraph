<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import CompareResultModal from './CompareResultModal.vue'
import DocumentWorkspace from './DocumentWorkspace.vue'
import EnvDiagnosticsModal from './EnvDiagnosticsModal.vue'
import MetricsModal from './MetricsModal.vue'
import { useDocuments } from '@/stores/documents'
import { LAYER_KEYS, LAYER_LABELS } from '@/cesium/layers'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useUiStore } from '@/stores/ui'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const ui = useUiStore()
const documents = useDocuments()
const workspace = ref<InstanceType<typeof DocumentWorkspace>>()
const metricsModal = ref<InstanceType<typeof MetricsModal>>()
const envModal = ref<InstanceType<typeof EnvDiagnosticsModal>>()
const compareResultModal = ref<InstanceType<typeof CompareResultModal>>()

onMounted(() => {
  void catalog.loadEnvDiagnostics()
})

// 环境诊断入口状态点：后端返回 warn/fail 或请求失败时给出直观提示（ok 或尚未检测不显示）
const envAlert = computed(
  () =>
    Boolean(catalog.envError) ||
    catalog.envStatus === 'warn' ||
    catalog.envStatus === 'fail',
)
const envAlertClass = computed(() => {
  if (catalog.envError || catalog.envStatus === 'fail') return 'fail'
  return catalog.envStatus === 'warn' ? 'warn' : ''
})
const envStatusText = computed(() => {
  if (catalog.envError) return `环境诊断失败：${catalog.envError}`
  if (catalog.envStatus === 'fail') return '环境诊断：存在失败项，点击查看排查建议'
  if (catalog.envStatus === 'warn') return '环境诊断：存在提醒项，点击查看详情'
  return '环境诊断'
})

// 后端顶层 status 只含 mission/Ollama（数据库是可选能力单列在 checks 里），
// 灯要把 database.ok 一起算进去，否则 MySQL 断开时仍显示绿色就绪
const healthOk = computed(() => {
  const health = catalog.health
  return health?.status === 'ok' && health.checks.database.ok
})
const healthText = computed(() => {
  const health = catalog.health
  if (!health) return '后端离线'
  const db = health.checks.database
  const ollama = health.checks.ollama
  return [
    db?.ok ? 'MySQL 已连接' : 'MySQL 未配置',
    ollama?.ok ? 'Ollama 在线' : 'Ollama 离线',
    health.checks.mission?.ok ? 'mission.exe 就绪' : 'mission.exe 缺失',
  ].join(' · ')
})
const imageryText = computed(() => {
  if (catalog.imageryMode === 'ion') return '在线影像'
  if (catalog.imageryMode === 'offline') return '离线网格底图'
  return catalog.cesium?.ion_enabled ? '影像加载中' : '离线网格底图'
})

async function syncWorkspace(): Promise<void> {
  const result = await scenario.sync()
  if (result && result.failed > 0) {
    ui.notify(`同步有 ${result.failed} 个目录失败：${result.errors[0] ?? ''}`, 'error')
  }
}
</script>

<template>
  <header class="topbar">
    <div class="brand">
      <span class="logo">AL</span>
      <div class="title">
        <strong>AfsimLangGraph</strong>
        <span class="muted">三维态势工作台</span>
      </div>
    </div>

    <div class="actions">
      <button class="btn docs-launch" aria-label="方案文档" @click="workspace?.open()">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
          <path d="M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8 M8 16h6" />
        </svg>
        方案文档<span v-if="documents.dirty" class="draft-dot" title="有未保存的草稿"></span>
      </button>
      <div class="layer-wrap">
        <button class="btn btn-ghost" @click="ui.layerMenuOpen = !ui.layerMenuOpen">
          图层
          <span class="muted">{{ imageryText }}</span>
        </button>
        <div v-if="ui.layerMenuOpen" class="layer-menu" @mouseleave="ui.layerMenuOpen = false">
          <label v-for="key in LAYER_KEYS" :key="key" class="layer-row">
            <input
              type="checkbox"
              :checked="scene.visibility[key]"
              @change="scene.toggleLayer(key)"
            />
            <span>{{ LAYER_LABELS[key] }}</span>
            <span class="muted count">{{ scene.counts[key] }}</span>
          </label>
        </div>
      </div>

      <button
        class="btn"
        :class="ui.compareOpen ? 'btn-primary' : 'btn-ghost'"
        @click="ui.toggleCompare"
      >
        {{ ui.compareOpen ? '关闭对比' : '并排对比' }}
      </button>

      <button
        class="btn btn-ghost"
        @click="compareResultModal?.open(scenario.selectedId, ui.compareId)"
      >
        结果对比
      </button>

      <button class="btn" :disabled="scenario.syncing" @click="syncWorkspace">
        {{ scenario.syncing ? '同步中…' : '同步本地库' }}
      </button>

      <button class="btn btn-ghost" @click="metricsModal?.open()">
        指标基线
      </button>

      <button
        class="btn btn-ghost diag-launch"
        :title="envStatusText"
        :aria-label="envStatusText"
        @click="envModal?.open()"
      >
        环境诊断
        <span
          v-if="envAlert"
          class="diag-dot"
          :class="envAlertClass"
          :title="envStatusText"
        ></span>
      </button>

      <div class="health" :title="healthText">
        <span class="dot" :class="healthOk ? 'ok' : 'warn'"></span>
        <span class="muted">{{ healthOk ? '就绪' : '受限' }}</span>
      </div>

      <button class="btn btn-ghost" @click="ui.toggleRight">
        {{ ui.rightOpen ? '收起右栏' : '展开右栏' }}
      </button>
      <button class="btn btn-ghost" @click="ui.toggleLeft">
        {{ ui.leftOpen ? '收起左栏' : '展开左栏' }}
      </button>
    </div>
  </header>
  <DocumentWorkspace ref="workspace" />
  <MetricsModal ref="metricsModal" />
  <EnvDiagnosticsModal ref="envModal" />
  <CompareResultModal ref="compareResultModal" />
</template>

<style scoped>
.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 12px;
  border-bottom: 1px solid var(--border);
  background: linear-gradient(180deg, rgba(13, 23, 38, 0.98), rgba(8, 14, 24, 0.95));
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.logo {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: linear-gradient(135deg, #38bdf8, #1d4ed8);
  color: #04121f;
  font-weight: 800;
  font-size: 12px;
}

.title {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.title strong {
  letter-spacing: 0.02em;
}

.actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.docs-launch { color: var(--accent); }
.draft-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--warn); }
.diag-launch { position: relative; }
.diag-dot { width: 7px; height: 7px; border-radius: 50%; margin-left: 2px; display: inline-block; }
.diag-dot.warn { background: var(--warn); box-shadow: 0 0 6px rgba(245, 158, 11, 0.8); }
.diag-dot.fail { background: #ef4444; box-shadow: 0 0 6px rgba(239, 68, 68, 0.85); }
@media (max-width: 1080px) {
  .title span, .layer-wrap button span, .health .muted { display: none; }
  .actions .btn { padding: 5px 7px; }
}
@media (max-width: 820px) {
  .title, .health { display: none; }
  .actions { overflow-x: auto; }
  .actions .layer-menu { position: fixed; left: 10px; top: 46px; right: auto; }
  .topbar { gap: 8px; min-width: 0; }
}

.layer-wrap {
  position: relative;
}

.layer-menu {
  position: absolute;
  right: 0;
  top: 34px;
  width: 230px;
  padding: 8px;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: rgba(11, 19, 31, 0.98);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.5);
  z-index: 40;
}

.layer-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 6px;
  border-radius: 6px;
  cursor: pointer;
}

.layer-row:hover {
  background: rgba(120, 155, 195, 0.1);
}

.layer-row .count {
  margin-left: auto;
  font-size: 11px;
}

.health {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 6px;
}

.dot.ok {
  background: var(--green);
  box-shadow: 0 0 8px rgba(34, 197, 94, 0.7);
}

.dot.warn {
  background: var(--warn);
  box-shadow: 0 0 8px rgba(245, 158, 11, 0.7);
}
</style>

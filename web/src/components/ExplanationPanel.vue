<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { RunDiagnostics, ScenarioDetail } from '@/api/types'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useUiStore } from '@/stores/ui'
import {
  buildResultExplanation,
  splitSuspectSegments,
  suspectFocusTarget,
  type SuggestionCategory,
} from '@/utils/resultExplanation'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const ui = useUiStore()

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
      /* 结果解释为只读辅助视图，诊断拉取失败不阻断其余说明 */
    }
  },
  { immediate: true },
)

const explanation = computed(() =>
  scenario.current
    ? buildResultExplanation(scenario.current as ScenarioDetail, diagnostics.value)
    : null,
)

const suggestionGroups = computed(() => {
  const order: SuggestionCategory[] = ['修改输入', '检查配置', '检查运行环境']
  const rows = explanation.value?.suggestions ?? []
  return order
    .map((category) => ({
      category,
      items: rows.filter((item) => item.category === category).map((item) => item.text),
    }))
    .filter((group) => group.items.length > 0)
})

function locate(name: string): void {
  const platform = scenario.current?.platforms.find((item) => item.name === name)
  if (!platform) return
  ui.leftOpen = true
  ui.leftTab = 'force'
  // 多实例声明在地图上没有同名实体，定位到首个实例（与 DetailPanel/ForceTree 同口径）
  scene.focus(suspectFocusTarget(platform))
}

function isSelected(name: string): boolean {
  return scene.selected === name || scene.selected.startsWith(`${name}_`)
}

function categoryClass(category: SuggestionCategory): string {
  if (category === '修改输入') return 'input'
  if (category === '检查配置') return 'config'
  return 'env'
}
</script>

<template>
  <div v-if="explanation" class="panel">
    <div class="overview">
      <span class="chip">{{ catalog.statusLabel(explanation.status) }}</span>
      <span class="chip" :class="explanation.deliverable ? 'ok' : 'bad'">
        {{ explanation.deliverable ? '可交付' : '不可交付' }}
      </span>
      <span class="chip">{{ catalog.modeLabel(explanation.mode) }}</span>
      <span class="chip">{{ catalog.formatLabel(explanation.format) }}</span>
      <span class="chip">尝试 {{ explanation.attempts }}</span>
    </div>

    <section v-if="explanation.suspects.length" class="callout suspects">
      <div class="callout-head">
        <strong>疑似原文未声明（{{ explanation.suspects.length }}）</strong>
        <span class="badge warn">平台数量告警</span>
      </div>
      <p class="hint">以下平台不在需求单位事实覆盖范围内；点击可在兵力树与三维场景中定位，核对后删除或补充原文描述：</p>
      <div class="suspect-list">
        <button
          v-for="item in explanation.suspects"
          :key="item.name"
          class="suspect"
          :class="{ active: isSelected(item.name) }"
          :title="`定位 ${item.name}`"
          @click="locate(item.name)"
        >
          <span class="mono">{{ item.name }}</span>
          <span v-if="item.side" class="muted">
            {{ catalog.sideLabel(item.side) }} · {{ item.role || '未知角色' }}
            <template v-if="item.count !== null"> · ×{{ item.count }}</template>
          </span>
        </button>
      </div>
    </section>

    <section class="card">
      <div class="section-title">原始需求（用户指定）</div>
      <p class="requirement">{{ explanation.requirement || '（无需求原文）' }}</p>
    </section>

    <section class="card">
      <div class="section-title">
        自动补全与默认取值
        <span class="count">{{ explanation.defaults.length }}</span>
      </div>
      <p v-if="!explanation.defaults.length" class="muted small">无默认补全记录</p>
      <ul v-else class="items">
        <li v-for="(item, index) in explanation.defaults" :key="index" class="item">
          <div class="item-head">
            <span class="tag">{{ item.name }}</span>
            <span v-if="item.code" class="mono code">{{ item.code }}</span>
          </div>
          <div class="detail">{{ item.detail }}</div>
        </li>
      </ul>
      <details v-if="explanation.autoNotes.length" class="notes">
        <summary>自动处理留痕（{{ explanation.autoNotes.length }}）</summary>
        <ul class="note-list">
          <li v-for="(note, index) in explanation.autoNotes" :key="index">{{ note }}</li>
        </ul>
      </details>
    </section>

    <section class="card">
      <div class="section-title">
        风险与告警
        <span class="count">{{ explanation.warnings.length }}</span>
      </div>
      <p v-if="!explanation.warnings.length" class="muted small">无告警</p>
      <ul v-else class="items">
        <li v-for="(item, index) in explanation.warnings" :key="index" class="item">
          <div class="item-head">
            <span class="tag">{{ item.name }}</span>
            <span v-if="item.code" class="mono code">{{ item.code }}</span>
          </div>
          <div class="detail">
            <template v-for="(segment, segIndex) in splitSuspectSegments(item.detail)" :key="segIndex">
              <mark v-if="segment.suspect" class="suspect-mark">{{ segment.text }}</mark>
              <template v-else>{{ segment.text }}</template>
            </template>
          </div>
        </li>
      </ul>
    </section>

    <section class="card">
      <div class="section-title">降级、失败与未满足项</div>
      <p
        v-if="
          !explanation.failReason &&
          !explanation.degradations.length &&
          !explanation.failedChecks.length &&
          !explanation.missionErrors.length
        "
        class="muted small"
      >
        无降级或失败
      </p>
      <div v-if="explanation.failReason" class="fail-reason">
        <span class="badge bad">失败原因</span>
        <span>{{ explanation.failReason }}</span>
      </div>
      <ul v-if="explanation.degradations.length" class="items">
        <li v-for="(item, index) in explanation.degradations" :key="index" class="item">
          <div class="item-head">
            <span class="tag">降级</span>
            <span v-if="item.code" class="mono code">{{ item.code }}</span>
            <span v-if="item.stage" class="muted">{{ item.stage }}</span>
          </div>
          <div v-if="item.detail" class="detail">{{ item.detail }}</div>
        </li>
      </ul>
      <ul v-if="explanation.failedChecks.length" class="items">
        <li v-for="(item, index) in explanation.failedChecks" :key="index" class="item">
          <div class="item-head">
            <span class="badge bad">未通过</span>
            <span class="tag">{{ item.name }}</span>
          </div>
          <div v-if="item.detail" class="detail">{{ item.detail }}</div>
        </li>
      </ul>
      <ul v-if="explanation.missionErrors.length" class="items">
        <li v-for="(text, index) in explanation.missionErrors" :key="index" class="item">
          <div class="item-head"><span class="badge bad">仿真错误</span></div>
          <div class="detail">{{ text }}</div>
        </li>
      </ul>
    </section>

    <section class="card">
      <div class="section-title">处理建议</div>
      <p v-if="!suggestionGroups.length" class="muted small">未发现需要处理的事项。</p>
      <div v-for="group in suggestionGroups" :key="group.category" class="suggestion-group">
        <span class="badge" :class="categoryClass(group.category)">{{ group.category }}</span>
        <ul class="suggestion-list">
          <li v-for="(text, index) in group.items" :key="index">{{ text }}</li>
        </ul>
      </div>
    </section>

    <section v-if="explanation.model?.available" class="card">
      <div class="section-title">模型调用</div>
      <div class="muted small">
        共 {{ explanation.model.totalCalls }} 次，失败 {{ explanation.model.failedCalls }} 次，耗时
        {{ explanation.model.totalElapsedSec.toFixed(2) }}s
      </div>
      <div v-if="explanation.model.models.length" class="muted small">
        {{ explanation.model.models.join('、') }}
      </div>
    </section>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.overview {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip.ok {
  color: #86efac;
  border-color: rgba(34, 197, 94, 0.45);
}

.chip.bad {
  color: #fca5a5;
  border-color: rgba(239, 68, 68, 0.45);
}

.callout {
  padding: 9px 10px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.72);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.callout.suspects {
  border-color: rgba(245, 158, 11, 0.5);
  background: rgba(245, 158, 11, 0.08);
}

.callout-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.hint {
  margin: 0;
  color: #fde68a;
  font-size: 11px;
  line-height: 1.5;
}

.suspect-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.suspect {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 5px 8px;
  border-radius: 7px;
  border: 1px solid rgba(245, 158, 11, 0.45);
  background: rgba(9, 16, 27, 0.6);
  cursor: pointer;
  text-align: left;
  font-size: 12px;
}

.suspect:hover,
.suspect.active {
  border-color: #f59e0b;
  background: rgba(245, 158, 11, 0.18);
}

.suspect .mono {
  color: #fde68a;
  font-weight: 600;
}

.card {
  padding: 9px 10px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.count {
  color: var(--muted);
  font-size: 11px;
  text-transform: none;
}

.requirement {
  margin: 0;
  font-size: 12px;
  color: #cbd5e1;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.items,
.suggestion-list,
.note-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.item {
  padding-bottom: 7px;
  border-bottom: 1px dashed var(--border);
}

.item:last-child {
  padding-bottom: 0;
  border-bottom: 0;
}

.item-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 3px;
}

.tag {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text);
}

.code {
  color: var(--muted);
  font-size: 10.5px;
}

.detail {
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.55;
  word-break: break-word;
}

.suspect-mark {
  background: rgba(245, 158, 11, 0.25);
  color: #fde68a;
  padding: 0 2px;
  border-radius: 3px;
}

.small {
  font-size: 11.5px;
  margin: 0;
}

.fail-reason {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 6px;
  font-size: 11.5px;
  color: #fca5a5;
  word-break: break-word;
  margin-bottom: 7px;
}

.badge.warn {
  color: #fcd34d;
  border-color: rgba(245, 158, 11, 0.45);
  background: rgba(245, 158, 11, 0.12);
}

.badge.bad {
  color: #fca5a5;
  border-color: rgba(239, 68, 68, 0.45);
  background: rgba(239, 68, 68, 0.12);
}

.badge.input {
  color: #93c5fd;
  border-color: rgba(59, 130, 246, 0.45);
  background: rgba(59, 130, 246, 0.12);
}

.badge.config {
  color: #c4b5fd;
  border-color: rgba(139, 92, 246, 0.45);
  background: rgba(139, 92, 246, 0.12);
}

.badge.env {
  color: #fca5a5;
  border-color: rgba(239, 68, 68, 0.45);
  background: rgba(239, 68, 68, 0.12);
}

.suggestion-group {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 8px;
}

.suggestion-group:last-child {
  margin-bottom: 0;
}

.suggestion-list {
  flex: 1;
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.5;
}

.suggestion-list li::before {
  content: '· ';
}

.notes {
  margin-top: 7px;
  border-top: 1px dashed var(--border);
  padding-top: 6px;
}

.notes summary {
  cursor: pointer;
  color: var(--muted);
  font-size: 11px;
}

.note-list {
  margin-top: 5px;
  gap: 3px;
  font-size: 11px;
  color: var(--muted);
  line-height: 1.5;
}

.note-list li::before {
  content: '· ';
}
</style>

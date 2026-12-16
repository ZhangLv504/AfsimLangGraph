<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '@/api/client'
import type { Mode, OutputFormat, RequirementPreview, ScenarioTemplate } from '@/api/types'
import RequirementPreviewCard from '@/components/RequirementPreviewCard.vue'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { STAGE_LABELS, STAGE_ORDER, useTaskStore } from '@/stores/task'
import { useTemplatesStore } from '@/stores/templates'
import { useUiStore } from '@/stores/ui'
import { templateName } from '@/utils/templates'

const task = useTaskStore()
const catalog = useCatalogStore()
const scenario = useScenarioStore()
const templates = useTemplatesStore()
const ui = useUiStore()

const requirement = ref(
  '红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架预警机在 31 度北 123 度东空域警戒；仿真 300 秒',
)
const mode = ref<Mode>('laydown')
const format = ref<OutputFormat>('single')
const fallbackToLaydown = ref(true)
const customerOverride = ref('')

const preview = ref<RequirementPreview | null>(null)
const previewSource = ref('')
const previewing = ref(false)
const previewError = ref('')
let previewSeq = 0
const previewStale = computed(
  () => preview.value !== null && previewSource.value !== requirement.value.trim(),
)
const templateDraftName = ref('')
const canSaveTemplate = computed(
  () => requirement.value.trim().length > 0 && !templates.saving,
)

onMounted(() => {
  void templates.load()
})

const samples = [
  '红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架预警机在 31 度北 123 度东空域警戒；仿真 300 秒',
  '红方防空营在 32 度北 118 度东部署，配 1 部预警雷达、1 部火控雷达与 1 个导弹连；蓝方 4 架战斗机从 30 度北 124 度东来袭；仿真 600 秒',
  '蓝方 1 颗侦察卫星在 550 公里高度 60 度倾角轨道过顶，红方 1 艘驱逐舰在 29 度北 122 度东海域巡逻；仿真 900 秒',
]

const canPreview = computed(() => requirement.value.trim().length > 0 && !previewing.value)
const canSubmit = computed(() => requirement.value.trim().length > 0 && !task.running)
const previewActionsDisabled = computed(
  () => task.running || previewing.value || requirement.value.trim().length === 0,
)
const stageIndex = computed(() => STAGE_ORDER.indexOf(task.stage))
const deliveryLabel = computed(() => {
  if (task.deliverable == null) return '未知'
  if (!task.deliverable) return task.resultStatus === 'unsupported' ? '不支持' : '未交付'
  return task.resultStatus === 'degraded' ? '降级交付' : '已交付'
})
const saveLabel = computed(() => {
  if (!task.saveStatus) return task.stage === 'error' ? '未确认' : '未入库'
  return { saved: '已入库', failed: '入库失败', disabled: '未启用' }[task.saveStatus]
})

async function runPreview(): Promise<void> {
  const text = requirement.value.trim()
  if (!text || previewing.value) return
  const seq = ++previewSeq
  previewing.value = true
  previewError.value = ''
  try {
    const result = await api.previewRequirement(text)
    if (seq !== previewSeq) return
    preview.value = result
    previewSource.value = text
  } catch (cause) {
    if (seq !== previewSeq) return
    previewError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    if (seq === previewSeq) previewing.value = false
  }
}

// 套用模板会改写需求/模式/格式，作废在途预览请求与旧确认状态
function applyTemplate(item: ScenarioTemplate): void {
  previewSeq += 1
  requirement.value = item.requirement
  mode.value = item.mode
  format.value = item.format
  fallbackToLaydown.value = true
  customerOverride.value = ''
  preview.value = null
  previewSource.value = ''
  previewError.value = ''
  previewing.value = false
  ui.notify(`已套用模板：${item.name}`)
}

async function saveTemplate(): Promise<void> {
  if (!canSaveTemplate.value) return
  const name = templateName(templateDraftName.value, requirement.value.trim().slice(0, 24))
  const saved = await templates.save({
    name,
    requirement: requirement.value.trim(),
    mode: mode.value,
    format: format.value,
  })
  if (saved) {
    templateDraftName.value = ''
    ui.notify(`模板已保存：${saved.name}`)
  } else if (templates.error) {
    ui.notify(templates.error, 'error')
  }
}

async function removeTemplate(item: ScenarioTemplate): Promise<void> {
  if (!window.confirm(`删除模板「${item.name}」？`)) return
  if (await templates.remove(item.id)) ui.notify(`已删除模板：${item.name}`)
  else if (templates.error) ui.notify(templates.error, 'error')
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return
  const override = customerOverride.value.trim()
  await task.submit({
    requirement: requirement.value.trim(),
    mode: mode.value,
    format: format.value,
    fallback_to_laydown: mode.value === 'tactic' ? fallbackToLaydown.value : true,
    customer_override: format.value === 'blueprint' && override ? override : null,
  })
}

async function openResult(): Promise<void> {
  if (!task.scenarioId) return
  const detail = await scenario.select(task.scenarioId)
  if (!detail) return
  ui.rightOpen = true
  ui.rightTab = detail.deliverable ? 'detail' : 'checks'
  if (detail.deliverable) ui.leftTab = 'force'
}
</script>

<template>
  <div class="panel">
    <div class="field">
      <label>自然语言需求</label>
      <textarea v-model="requirement" class="textarea" rows="5" spellcheck="false"></textarea>
    </div>

    <div class="samples">
      <button
        v-for="(sample, index) in samples"
        :key="index"
        class="chip sample"
        :title="sample"
        @click="requirement = sample"
      >
        示例 {{ index + 1 }}
      </button>
    </div>

    <div class="field template-box">
      <div class="template-head">
        <label>常用模板</label>
        <span class="muted">{{ templates.items.length }} 个</span>
      </div>
      <div class="template-save">
        <input
          v-model="templateDraftName"
          class="input"
          maxlength="80"
          placeholder="模板名称（可选，留空取需求开头）"
        />
        <button class="btn" :disabled="!canSaveTemplate" @click="saveTemplate">
          {{ templates.saving ? '保存中…' : '保存为模板' }}
        </button>
      </div>
      <div v-if="templates.items.length" class="template-list">
        <div v-for="item in templates.items" :key="item.id" class="template-item">
          <div class="template-info">
            <div class="template-title">{{ item.name }}</div>
            <div class="template-meta muted">
              {{ catalog.modeLabel(item.mode) }} · {{ catalog.formatLabel(item.format) }}
            </div>
            <div class="template-req muted" :title="item.requirement">{{ item.requirement }}</div>
          </div>
          <div class="template-actions">
            <button class="btn tiny" @click="applyTemplate(item)">套用</button>
            <button class="btn btn-ghost tiny" @click="removeTemplate(item)">删除</button>
          </div>
        </div>
      </div>
      <p v-else class="template-empty muted">
        {{ templates.loading ? '模板加载中…' : '暂无模板：可把当前需求保存为模板，或从历史方案详情存为模板。' }}
      </p>
      <p v-if="templates.error" class="message error" role="alert">{{ templates.error }}</p>
    </div>

    <div class="field">
      <label>生成模式</label>
      <div class="radio-group">
        <label
          v-for="item in catalog.modeOptions"
          :key="item.key"
          class="radio-pill"
          :class="{ active: mode === item.key }"
        >
          <input v-model="mode" type="radio" name="gen-mode" :value="item.key" />
          <span>{{ item.label }}</span>
        </label>
      </div>
    </div>

    <div class="field">
      <label>输出格式</label>
      <div class="radio-group">
        <label
          v-for="item in catalog.formatOptions"
          :key="item.key"
          class="radio-pill"
          :class="{ active: format === item.key }"
        >
          <input v-model="format" type="radio" name="gen-format" :value="item.key" />
          <span>{{ item.label }}</span>
        </label>
      </div>
    </div>

    <label v-if="mode === 'tactic'" class="check-row">
      <input v-model="fallbackToLaydown" type="checkbox" />
      <span>行为失败时保底纯态势（取消勾选为严格模式）</span>
    </label>

    <div v-if="format === 'blueprint'" class="field">
      <label>客户组件覆盖表（可选 JSON 路径）</label>
      <input
        v-model="customerOverride"
        class="input"
        placeholder="例如：customer.json（相对工程根或绝对路径）"
      />
    </div>

    <div class="actions">
      <button class="btn" :disabled="!canPreview" @click="runPreview">
        {{ previewing ? '解析中…' : '预览需求' }}
      </button>
      <button class="btn btn-primary submit" :disabled="!canSubmit" @click="submit">
        {{ task.running ? '生成中…' : '提交生成' }}
      </button>
    </div>
    <p class="preview-hint muted">预览只做确定性解析，不调用模型；简单需求可直接提交生成。</p>
    <p v-if="previewError" class="message error" role="alert">{{ previewError }}</p>
    <RequirementPreviewCard
      v-if="preview"
      :preview="preview"
      :stale="previewStale"
      :disabled="previewActionsDisabled"
      @confirm="submit"
      @refresh="runPreview"
    />

    <div v-if="task.taskId" class="progress-card">
      <div class="progress-head">
        <span class="mono">{{ task.runId || task.taskId }}</span>
        <span class="muted">{{ task.progress }}%</span>
      </div>

      <div class="bar">
        <div class="bar-fill" :style="{ width: `${task.progress}%` }"></div>
      </div>

      <div class="stages">
        <span
          v-for="(stage, index) in STAGE_ORDER"
          :key="stage"
          class="stage"
          :class="{
            done: stage !== 'done' ? index < stageIndex : task.stage === 'done',
            current: stage === task.stage,
            failed: task.stage === 'error',
          }"
        >
          {{ STAGE_LABELS[stage] }}
        </span>
      </div>

      <dl v-if="task.finished" class="outcomes">
        <div><dt>执行</dt><dd>{{ task.stage === 'error' ? '中断' : '完成' }}</dd></div>
        <div><dt>交付</dt><dd>{{ deliveryLabel }}</dd></div>
        <div><dt>数据库</dt><dd>{{ saveLabel }}</dd></div>
      </dl>
      <p role="status" class="message" :class="{ error: task.error }">
        {{ task.error || task.message || '等待服务端事件' }}
      </p>

      <button
        v-if="task.scenarioId"
        class="btn btn-primary"
        style="width: 100%"
        @click="openResult"
      >
        {{ task.deliverable === true ? '查看方案与三维态势' : '查看报告' }}
      </button>
    </div>
    <p v-else-if="task.error" class="message error" role="alert">{{ task.error }}</p>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.samples {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.sample {
  cursor: pointer;
  border-style: dashed;
}

.template-box {
  padding: 8px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.55);
  gap: 6px;
}

.template-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11.5px;
}

.template-save {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 6px;
}

.template-save .input {
  min-width: 0;
  height: 28px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.9);
  color: var(--text);
  font-size: 12px;
}

.template-save .btn {
  padding: 4px 8px;
  font-size: 11.5px;
  white-space: nowrap;
}

.template-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 168px;
  overflow-y: auto;
}

.template-item {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(8, 15, 26, 0.7);
}

.template-info {
  min-width: 0;
  flex: 1;
}

.template-title {
  font-size: 12px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-meta {
  font-size: 10.5px;
  margin-top: 1px;
}

.template-req {
  font-size: 10.5px;
  margin-top: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-actions {
  display: flex;
  flex-direction: column;
  gap: 3px;
  flex: none;
}

.template-actions .tiny {
  padding: 1px 7px;
  font-size: 11px;
}

.template-empty {
  margin: 0;
  font-size: 11px;
  line-height: 1.5;
}

.radio-group {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.radio-pill {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.72);
  font-size: 11.5px;
  cursor: pointer;
}

.radio-pill.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.check-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}

.submit {
  width: 100%;
  justify-content: center;
  padding: 8px;
}

.actions {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.actions .btn {
  justify-content: center;
  padding: 8px;
}

.preview-hint {
  margin: -4px 0 0;
  font-size: 10.5px;
  line-height: 1.5;
}

.progress-card {
  padding: 10px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: rgba(8, 15, 26, 0.72);
}

.progress-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  gap: 8px;
}

.progress-head .mono {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bar {
  height: 5px;
  border-radius: 3px;
  background: rgba(120, 155, 195, 0.18);
  overflow: hidden;
}

.bar-fill {
  height: 100%;
  background: linear-gradient(90deg, #0ea5e9, #38bdf8);
  transition: width 0.35s ease;
}

.stages {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 9px 0 6px;
}

.stage {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 10.5px;
  color: var(--muted);
  border: 1px solid var(--border);
}

.stage.done {
  color: #86efac;
  border-color: rgba(34, 197, 94, 0.4);
}

.stage.current {
  color: #04121f;
  background: var(--accent);
  border-color: var(--accent);
  font-weight: 600;
}

.stage.failed.current {
  background: var(--danger);
  border-color: var(--danger);
  color: #fff;
}

.outcomes {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  margin: 10px 0;
  padding: 8px 0;
  border-block: 1px solid var(--border);
  font-size: 12px;
}

.outcomes dt {
  color: var(--muted);
}

.outcomes dd {
  margin: 3px 0 0;
  font-weight: 600;
}

.message {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--muted);
  word-break: break-all;
}

.message.error {
  color: #fca5a5;
}
</style>

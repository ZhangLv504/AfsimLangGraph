// 生成任务状态：提交 → SSE 阶段流 → 终态；SSE 断线时自动回退到轮询。

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, ApiError, openTaskStream } from '@/api/client'
import type { GeneratePayload, SaveStatus, TaskEvent, TaskSnapshot } from '@/api/types'

export const STAGE_LABELS: Record<string, string> = {
  queued: '排队',
  parsing: '解析需求',
  normalizing: '归一化',
  rendering: '渲染工程',
  simulating: '仿真执行',
  evaluating: '验收取证',
  done: '完成',
  error: '失败',
}

export const STAGE_ORDER = [
  'queued',
  'parsing',
  'normalizing',
  'rendering',
  'simulating',
  'evaluating',
  'done',
]

export const useTaskStore = defineStore('task', () => {
  const taskId = ref('')
  const runId = ref('')
  const stage = ref('')
  const progress = ref(0)
  const message = ref('')
  const events = ref<TaskEvent[]>([])
  const running = ref(false)
  const error = ref('')
  const scenarioId = ref<number | null>(null)
  const resultStatus = ref<string | null>(null)
  const deliverable = ref<boolean | null>(null)
  const saveStatus = ref<SaveStatus | null>(null)

  let closeStream: (() => void) | null = null
  let pollTimer = 0

  const stageLabel = computed(() => STAGE_LABELS[stage.value] ?? stage.value)
  const finished = computed(() => stage.value === 'done' || stage.value === 'error')

  function applyEvent(event: TaskEvent | TaskSnapshot): void {
    if (event.task_id !== taskId.value || finished.value) return
    stage.value = event.stage
    progress.value = event.progress
    message.value = event.message
    error.value = ''
    if (event.run_id) runId.value = event.run_id
    if (!finished.value) return
    running.value = false
    stopPolling()
    if (stage.value === 'error') {
      error.value = event.error || event.message || '任务失败'
      return
    }
    resultStatus.value = event.result_status ?? null
    deliverable.value = event.deliverable ?? null
    // 旧版 SSE 只有 scenario_id，不能从旧版固定的完成文案推断保存或交付。
    const saved = event.db_saved !== false && (event.save_status ?? 'saved') === 'saved'
    scenarioId.value = saved && event.scenario_id && event.scenario_id > 0 ? event.scenario_id : null
    saveStatus.value = event.save_status ?? (scenarioId.value ? 'saved' : null)
    if (event.save_status == null) {
      message.value = scenarioId.value ? '任务完成，报告已入库' : '任务完成，报告未入库'
    }
  }

  function stopPolling(): void {
    if (pollTimer) {
      window.clearTimeout(pollTimer)
      pollTimer = 0
    }
  }

  async function pollOnce(): Promise<void> {
    const id = taskId.value
    if (!id || finished.value) return
    try {
      applyEvent(await api.task(id))
    } catch (cause) {
      if (id !== taskId.value || finished.value) return
      if (cause instanceof ApiError && cause.status === 404) {
        running.value = false
        error.value = '服务端已无此任务记录，结果未知。请按运行编号核对历史方案。'
        stopPolling()
        return
      }
      error.value = '任务状态暂不可用，正在重试'
    }
    if (id === taskId.value && !finished.value) {
      pollTimer = window.setTimeout(pollOnce, 1200)
    }
  }

  function startPolling(): void {
    stopPolling()
    void pollOnce()
  }

  function reset(): void {
    closeStream?.()
    closeStream = null
    stopPolling()
    taskId.value = ''
    runId.value = ''
    stage.value = ''
    progress.value = 0
    message.value = ''
    events.value = []
    running.value = false
    error.value = ''
    scenarioId.value = null
    resultStatus.value = null
    deliverable.value = null
    saveStatus.value = null
  }

  async function submit(payload: GeneratePayload): Promise<void> {
    reset()
    running.value = true
    try {
      const created = await api.generate(payload)
      taskId.value = created.task_id
      runId.value = created.run_id
      stage.value = created.stage
      closeStream = openTaskStream(created.task_id, {
        onEvent: (event) => {
          if (event.task_id !== taskId.value || finished.value) return
          events.value.push(event)
          applyEvent(event)
        },
        onError: (text) => {
          if (created.task_id !== taskId.value || finished.value) return
          closeStream?.()
          message.value = text
          // SSE 不可用时改用轮询，任务本身仍在对端继续跑
          startPolling()
        },
      })
    } catch (cause) {
      running.value = false
      error.value = cause instanceof Error ? cause.message : String(cause)
    }
  }

  return {
    taskId,
    runId,
    stage,
    stageLabel,
    progress,
    message,
    events,
    running,
    finished,
    error,
    scenarioId,
    resultStatus,
    deliverable,
    saveStatus,
    submit,
    reset,
    startPolling,
  }
})

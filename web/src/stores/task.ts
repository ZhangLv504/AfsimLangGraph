// 生成任务状态：提交 → SSE 阶段流 → 终态；SSE 断线时自动回退到轮询。

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, openTaskStream } from '@/api/client'
import type { GeneratePayload, TaskEvent, TaskSnapshot } from '@/api/types'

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

  let closeStream: (() => void) | null = null
  let pollTimer = 0

  const stageLabel = computed(() => STAGE_LABELS[stage.value] ?? stage.value)
  const finished = computed(() => stage.value === 'done' || stage.value === 'error')

  function applyEvent(event: TaskEvent): void {
    stage.value = event.stage
    progress.value = event.progress
    message.value = event.message
    if (event.run_id) runId.value = event.run_id
    if (event.scenario_id) scenarioId.value = event.scenario_id
    if (event.stage === 'error') {
      running.value = false
      error.value = event.error || event.message || '任务失败'
    }
    if (event.stage === 'done') {
      running.value = false
      if (!event.scenario_id) error.value = '任务完成但未写入数据库，可在历史列表手动同步'
    }
  }

  function stopPolling(): void {
    if (pollTimer) {
      window.clearInterval(pollTimer)
      pollTimer = 0
    }
  }

  function pollOnce(): void {
    if (!taskId.value) return
    api
      .task(taskId.value)
      .then((snapshot: TaskSnapshot) => {
        if (snapshot.stage !== stage.value || snapshot.finished) {
          applyEvent({
            task_id: snapshot.task_id,
            stage: snapshot.stage,
            progress: snapshot.progress,
            message: snapshot.message,
            run_id: snapshot.run_id,
            scenario_id: snapshot.scenario_id,
            error: snapshot.error,
            timestamp: snapshot.created_at,
          })
        }
        if (snapshot.finished) stopPolling()
      })
      .catch(() => stopPolling())
  }

  function startPolling(): void {
    stopPolling()
    pollTimer = window.setInterval(pollOnce, 1200)
    pollOnce()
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
          events.value.push(event)
          applyEvent(event)
        },
        onError: (text) => {
          error.value = text
          // SSE 不可用时改用轮询，任务本身仍在对端继续跑
          if (!finished.value) startPolling()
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
    submit,
    reset,
    startPolling,
  }
})

import type { ModelCallStageSummary, RunDiagnostics } from '@/api/types'

export function formatLatencyMs(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value) || value < 0) return '无数据'
  if (value >= 1000) return `${(value / 1000).toFixed(2)}s`
  return `${value.toFixed(1)}ms`
}

export function formatRatioDisplay(
  rate: number | null | undefined,
  numerator: number,
  denominator: number,
): string {
  if (rate == null || denominator <= 0) return '无数据'
  return `${(rate * 100).toFixed(1)}% (${numerator}/${denominator})`
}

export function formatStartupKind(kind: string | null | undefined): string {
  if (kind === 'cold') return '冷启动'
  if (kind === 'warm') return '热启动'
  return '未知'
}

export function formatFourState(diag: Pick<
  RunDiagnostics,
  'execution_stage' | 'result_status' | 'deliverable' | 'save_status' | 'summary_text'
>): string {
  if (diag.summary_text) return diag.summary_text
  const execText = diag.execution_stage || 'unknown'
  const delivText =
    diag.deliverable === true
      ? diag.result_status === 'degraded'
        ? '已降级交付'
        : '已交付'
      : diag.deliverable === false
        ? '未交付'
        : '交付未知'
  const saveText = diag.save_status || '保存未知'
  return `${execText} · ${delivText} · ${saveText}`
}

export function formatModelStageLine(item: ModelCallStageSummary): string {
  const failText = item.failed > 0 ? `，失败 ${item.failed}` : ''
  return `${item.stage}: ${item.calls} 次${failText}（${item.elapsed_sec.toFixed(2)}s）`
}

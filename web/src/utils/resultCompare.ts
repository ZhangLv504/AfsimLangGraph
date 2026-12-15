// S3-3-1 运行结果对比：把两个方案的摘要/检查/告警/降级/平台构成/模型调用整理成并排差异。
// 纯函数、不依赖 Vue 与浏览器 API，便于测试。

import type { CheckItem, RunDiagnostics, ScenarioDetail } from '@/api/types'

export interface CompareRow {
  label: string
  left: string
  right: string
  changed: boolean
}

export type CheckState = 'passed' | 'failed' | 'missing'
export type CheckDirection = 'fixed' | 'regressed' | 'added' | 'removed'

export interface CheckChange {
  name: string
  left: CheckState
  right: CheckState
  direction: CheckDirection
  leftDetail: string
  rightDetail: string
}

export interface SameFailedCheck {
  name: string
  leftDetail: string
  rightDetail: string
}

export interface WarningDiff {
  left: string[]
  right: string[]
  added: string[]
  removed: string[]
  common: string[]
}

export interface DegradationDiff {
  left: string[]
  right: string[]
  added: string[]
  removed: string[]
  common: string[]
}

export interface PlatformDiff {
  key: string
  side: string
  role: string
  left: number
  right: number
  delta: number
}

export interface ResultComparison {
  requirementChanged: boolean
  overview: CompareRow[]
  checks: {
    total: number
    changes: CheckChange[]
    sameFailed: SameFailedCheck[]
  }
  warnings: WarningDiff
  degradations: DegradationDiff
  platforms: {
    totalLeft: number
    totalRight: number
    changes: PlatformDiff[]
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function asText(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function diffSets(left: string[], right: string[]) {
  const leftSet = new Set(left)
  const rightSet = new Set(right)
  return {
    left,
    right,
    added: right.filter((item) => !leftSet.has(item)),
    removed: left.filter((item) => !rightSet.has(item)),
    common: left.filter((item) => rightSet.has(item)),
  }
}

function warningLabels(detail: ScenarioDetail): string[] {
  const manifest = asRecord(detail.manifest)
  const raw = manifest?.['warnings']
  const labels: string[] = []
  if (Array.isArray(raw) && raw.length) {
    for (const item of raw) {
      const row = asRecord(item)
      if (!row) continue
      const name = asText(row['name'])
      const code = asText(row['code'])
      const label = code ? `${name}(${code})` : name
      if (label && !labels.includes(label)) labels.push(label)
    }
    return labels
  }
  for (const check of detail.checks ?? []) {
    if (check.severity !== 'warning') continue
    if (check.name && !labels.includes(check.name)) labels.push(check.name)
  }
  return labels
}

function degradationCodes(detail: ScenarioDetail): string[] {
  const manifest = asRecord(detail.manifest)
  const raw = manifest?.['degradations']
  if (!Array.isArray(raw)) return []
  const codes: string[] = []
  for (const item of raw) {
    const row = asRecord(item)
    const code = asText(row?.['code'])
    if (code && !codes.includes(code)) codes.push(code)
  }
  return codes
}

function platformCounts(
  detail: ScenarioDetail,
): Map<string, { side: string; role: string; count: number }> {
  const result = new Map<string, { side: string; role: string; count: number }>()
  for (const platform of detail.platforms ?? []) {
    const side = platform.side || '未知'
    const role = platform.role || platform.name || '未知'
    const key = `${side}/${role}`
    const count = Number.isFinite(Number(platform.count)) ? Number(platform.count) : 1
    const current = result.get(key)
    if (current) current.count += count
    else result.set(key, { side, role, count })
  }
  return result
}

const MISSION_RUN_FIELDS = ['exit_code', 'elapsed_sec', 'timed_out', 'environment_errors'] as const

function missionStatus(detail: ScenarioDetail): string {
  const manifest = asRecord(detail.manifest)
  const mission = asRecord(manifest?.['mission'])
  const hasRunFields = mission
    ? MISSION_RUN_FIELDS.some((key) => key in mission)
    : false
  if (hasRunFields) return mission?.['ok'] === true ? '成功' : '失败'
  if (mission?.['ok'] === true) return '成功'
  if (!detail.attempts) return '未执行'
  return detail.mission_ok ? '成功' : '失败'
}

function mergeDetails(details: string[]): string {
  const unique: string[] = []
  for (const detail of details) {
    const text = (detail || '').trim()
    if (text && !unique.includes(text)) unique.push(text)
  }
  return unique.join('；')
}

function summarizeGroup(checks: CheckItem[], name: string): { state: CheckState; detail: string } {
  const matched = checks.filter((item) => item.name === name)
  if (!matched.length) return { state: 'missing', detail: '' }
  const failed = matched.filter((item) => !item.ok)
  if (failed.length) {
    return { state: 'failed', detail: mergeDetails(failed.map((item) => item.detail)) }
  }
  return { state: 'passed', detail: mergeDetails(matched.map((item) => item.detail)) }
}

function directionFor(left: CheckState, right: CheckState): CheckDirection {
  if (left === 'missing') return 'added'
  if (right === 'missing') return 'removed'
  return left === 'failed' ? 'fixed' : 'regressed'
}

export function compareScenarioResults(
  left: ScenarioDetail,
  right: ScenarioDetail,
  leftDiagnostics?: RunDiagnostics | null,
  rightDiagnostics?: RunDiagnostics | null,
): ResultComparison {
  const overview: CompareRow[] = []
  const addRow = (label: string, l: string, r: string): void => {
    overview.push({ label, left: l, right: r, changed: l !== r })
  }

  addRow('状态', left.status || '—', right.status || '—')
  addRow('可交付', left.deliverable ? '是' : '否', right.deliverable ? '是' : '否')
  addRow('模式', left.mode || '—', right.mode || '—')
  addRow('格式', left.format || left.chain || '—', right.format || right.chain || '—')
  addRow('平台数量', String(left.platform_count ?? 0), String(right.platform_count ?? 0))
  addRow('尝试次数', String(left.attempts ?? 0), String(right.attempts ?? 0))
  addRow('仿真任务', missionStatus(left), missionStatus(right))
  addRow(
    '仿真时长',
    `${Math.round(Number(left.duration_sec) || 0)} s`,
    `${Math.round(Number(right.duration_sec) || 0)} s`,
  )
  addRow('行为层', left.behavior_layer || 'none', right.behavior_layer || 'none')
  addRow(
    '标签',
    (left.tags ?? []).join('、') || '—',
    (right.tags ?? []).join('、') || '—',
  )

  const leftModel = leftDiagnostics?.model_calls?.available
    ? leftDiagnostics.model_calls
    : null
  const rightModel = rightDiagnostics?.model_calls?.available
    ? rightDiagnostics.model_calls
    : null
  if (leftModel || rightModel) {
    const calls = (item: typeof leftModel): string =>
      item ? `${item.total_calls} 次` : '无数据'
    const failed = (item: typeof leftModel): string =>
      item ? `${item.failed_calls} 次` : '无数据'
    const elapsed = (item: typeof leftModel): string =>
      item ? `${item.total_elapsed_sec.toFixed(2)} s` : '无数据'
    addRow('模型调用', calls(leftModel), calls(rightModel))
    addRow('模型调用失败', failed(leftModel), failed(rightModel))
    addRow('模型调用耗时', elapsed(leftModel), elapsed(rightModel))
  }

  const checkNames: string[] = []
  for (const check of [...(left.checks ?? []), ...(right.checks ?? [])]) {
    if (check.name && !checkNames.includes(check.name)) checkNames.push(check.name)
  }
  const changes: CheckChange[] = []
  const sameFailed: SameFailedCheck[] = []
  for (const name of checkNames) {
    const l = summarizeGroup(left.checks ?? [], name)
    const r = summarizeGroup(right.checks ?? [], name)
    if (l.state !== r.state) {
      changes.push({
        name,
        left: l.state,
        right: r.state,
        direction: directionFor(l.state, r.state),
        leftDetail: l.detail,
        rightDetail: r.detail,
      })
    } else if (l.state === 'failed') {
      sameFailed.push({ name, leftDetail: l.detail, rightDetail: r.detail })
    }
  }

  const leftPlatforms = platformCounts(left)
  const rightPlatforms = platformCounts(right)
  const platformKeys = [
    ...new Set([...leftPlatforms.keys(), ...rightPlatforms.keys()]),
  ].sort()
  const platformChanges: PlatformDiff[] = []
  let totalLeft = 0
  let totalRight = 0
  for (const key of platformKeys) {
    const lEntry = leftPlatforms.get(key)
    const rEntry = rightPlatforms.get(key)
    const lCount = lEntry?.count ?? 0
    const rCount = rEntry?.count ?? 0
    totalLeft += lCount
    totalRight += rCount
    if (lCount !== rCount) {
      const sample = lEntry ?? rEntry
      platformChanges.push({
        key,
        side: sample?.side ?? '',
        role: sample?.role ?? '',
        left: lCount,
        right: rCount,
        delta: rCount - lCount,
      })
    }
  }

  return {
    requirementChanged: (left.requirement_text ?? '') !== (right.requirement_text ?? ''),
    overview,
    checks: { total: checkNames.length, changes, sameFailed },
    warnings: diffSets(warningLabels(left), warningLabels(right)),
    degradations: diffSets(degradationCodes(left), degradationCodes(right)),
    platforms: { totalLeft, totalRight, changes: platformChanges },
  }
}

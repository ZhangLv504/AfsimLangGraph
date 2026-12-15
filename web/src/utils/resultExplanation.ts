// S3-1 结果解释：把 manifest / checks / 诊断整理成用户可读的分类视图。
// 纯函数、不依赖 Vue 与浏览器 API，便于 SSR 和 node:test 直接验证。

import type { CheckItem, Platform, RunDiagnostics, ScenarioDetail } from '@/api/types'
import { instanceNames } from '@/utils/platform'

export type SuggestionCategory = '修改输入' | '检查配置' | '检查运行环境'

export interface ExplanationWarning {
  name: string
  code: string
  detail: string
}

export interface ExplanationDegradation {
  code: string
  stage: string
  detail: string
}

export interface SuspectPlatform {
  name: string
  side: string
  role: string
  count: number | null
  model: string
}

export interface ExplanationSuggestion {
  category: SuggestionCategory
  text: string
}

export interface ModelUsageSummary {
  available: boolean
  totalCalls: number
  failedCalls: number
  totalElapsedSec: number
  models: string[]
}

export interface ResultExplanation {
  requirement: string
  status: string
  deliverable: boolean
  attempts: number
  mode: string
  format: string
  suspects: SuspectPlatform[]
  defaults: ExplanationWarning[]
  warnings: ExplanationWarning[]
  autoNotes: string[]
  degradations: ExplanationDegradation[]
  failReason: string
  failedChecks: Array<{ name: string; detail: string }>
  missionErrors: string[]
  model: ModelUsageSummary | null
  suggestions: ExplanationSuggestion[]
}

export interface SuspectSegment {
  text: string
  suspect: boolean
}

const SUSPECT_MARKER = '疑似原文未声明：'
const DEFAULT_CODES = new Set([
  'DEFAULT_POSITION',
  'DEFAULT_SEPARATION',
  'DEFAULT_ROUTE',
  'DEFAULT_PATROL_AREA',
])
// F3 四个默认取值告警名：精确匹配，避免“默认角色兜底”被 startsWith('默认') 误归入默认取值
const DEFAULT_NAMES = new Set(['默认位置', '默认间距', '默认航路', '默认巡逻区'])
const MISSION_RUN_FIELDS = ['exit_code', 'elapsed_sec', 'timed_out', 'environment_errors'] as const

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function asText(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function asTextList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
}

/** 从「平台数量」warning 末尾解析“疑似原文未声明：a、b”中的平台名。 */
export function parseSuspectPlatforms(detail: string): string[] {
  const index = detail.indexOf(SUSPECT_MARKER)
  if (index < 0) return []
  const tail = detail.slice(index + SUSPECT_MARKER.length).split(/[；;。\n]/)[0] ?? ''
  const names = tail
    .split('、')
    .map((item) => item.trim())
    .filter(Boolean)
  return [...new Set(names)]
}

/** 把 warning detail 切成普通段与“疑似原文未声明”高亮段，供面板内联高亮。 */
export function splitSuspectSegments(detail: string): SuspectSegment[] {
  const index = detail.indexOf(SUSPECT_MARKER)
  if (index < 0) return [{ text: detail, suspect: false }]
  return [
    { text: detail.slice(0, index + SUSPECT_MARKER.length), suspect: false },
    { text: detail.slice(index + SUSPECT_MARKER.length), suspect: true },
  ]
}

function parseWarnings(
  manifest: Record<string, unknown> | null,
  checks: CheckItem[],
): ExplanationWarning[] {
  const raw = manifest?.['warnings']
  if (Array.isArray(raw) && raw.length) {
    const rows: ExplanationWarning[] = []
    for (const item of raw) {
      const row = asRecord(item)
      if (!row) continue
      const name = asText(row['name'])
      const detail = asText(row['detail'])
      if (!name && !detail) continue
      rows.push({ name, code: asText(row['code']), detail })
    }
    return rows
  }
  // 旧报告或未落 warnings 快照时退回 checks 里的 warning 项
  return checks
    .filter((check) => check.severity === 'warning')
    .map((check) => ({ name: check.name, code: '', detail: check.detail }))
}

function isDefaultWarning(warning: ExplanationWarning): boolean {
  return DEFAULT_CODES.has(warning.code) || DEFAULT_NAMES.has(warning.name)
}

/** 疑似平台的聚焦目标：多实例声明取首个实例名，与 ForceTree/DetailPanel 的地图实体口径一致。 */
export function suspectFocusTarget(
  platform: Pick<Platform, 'name' | 'count'>,
): string {
  return instanceNames(platform as Platform)[0] ?? platform.name
}

export function buildResultExplanation(
  detail: ScenarioDetail,
  diagnostics?: RunDiagnostics | null,
): ResultExplanation {
  const manifest = asRecord(detail.manifest)
  const checks = detail.checks ?? []
  const allWarnings = parseWarnings(manifest, checks)
  const defaults = allWarnings.filter(isDefaultWarning)
  const warnings = allWarnings.filter((item) => !isDefaultWarning(item))

  const suspectNames: string[] = []
  for (const warning of allWarnings) {
    for (const name of parseSuspectPlatforms(warning.detail)) {
      if (!suspectNames.includes(name)) suspectNames.push(name)
    }
  }
  const platformByName = new Map((detail.platforms ?? []).map((platform) => [platform.name, platform]))
  const suspects: SuspectPlatform[] = suspectNames.map((name) => {
    const platform = platformByName.get(name)
    return {
      name,
      side: platform?.side ?? '',
      role: platform?.role ?? '',
      count: typeof platform?.count === 'number' ? platform.count : null,
      model: platform?.model ?? '',
    }
  })

  const rawDegradations = manifest?.['degradations']
  const degradations: ExplanationDegradation[] = []
  if (Array.isArray(rawDegradations)) {
    for (const item of rawDegradations) {
      const row = asRecord(item)
      if (!row) continue
      const entry = {
        code: asText(row['code']),
        stage: asText(row['stage']),
        detail: asText(row['detail']),
      }
      if (entry.code || entry.detail) degradations.push(entry)
    }
  }

  const failReason = asText(manifest?.['fail_reason']) || asText(manifest?.['parse_error'])
  const failedChecks = checks
    .filter((check) => !check.ok)
    .map((check) => ({ name: check.name, detail: check.detail }))
  const mission = asRecord(manifest?.['mission'])
  // 早期拦截/解析失败时后端只写占位 mission（ok=false + 与 fail_reason 相同的 errors），
  // mission.exe 从未运行；有运行字段、ok=true 或 attempts>0 且存在非占位错误/无错误才视为真执行。
  const missionRunFields = mission
    ? MISSION_RUN_FIELDS.some((key) => key in mission)
    : false
  const rawMissionErrors = mission ? asTextList(mission['errors']) : []
  const filteredMissionErrors = rawMissionErrors.filter(
    (error) => error.trim() !== '' && error.trim() !== failReason.trim(),
  )
  const attemptsPositive = typeof detail.attempts === 'number' && detail.attempts > 0
  const missionExecuted = Boolean(
    mission &&
      (missionRunFields ||
        mission['ok'] === true ||
        (attemptsPositive &&
          (rawMissionErrors.length === 0 || filteredMissionErrors.length > 0))),
  )
  const missionErrors = missionExecuted ? filteredMissionErrors : []
  const missionFailed = missionExecuted && (mission?.['ok'] === false || missionErrors.length > 0)
  const laydown = asRecord(detail.laydown)
  const autoNotes = asTextList(laydown?.['auto_notes'])

  const modelCalls = diagnostics?.model_calls
  const model: ModelUsageSummary | null = modelCalls?.available
    ? {
        available: true,
        totalCalls: modelCalls.total_calls,
        failedCalls: modelCalls.failed_calls,
        totalElapsedSec: modelCalls.total_elapsed_sec,
        models: modelCalls.models ?? [],
      }
    : null

  const suggestions: ExplanationSuggestion[] = []
  const seen = new Set<string>()
  const add = (category: SuggestionCategory, text: string): void => {
    const key = `${category}|${text}`
    if (seen.has(key)) return
    seen.add(key)
    suggestions.push({ category, text })
  }

  if (suspects.length) {
    add(
      '修改输入',
      `核对原文后删除未声明平台：${suspects.map((item) => item.name).join('、')}；若确需保留，请在需求中补充对应描述`,
    )
  }

  const warningNames = new Set(warnings.map((item) => item.name))
  const warningCodes = new Set(warnings.map((item) => item.code))
  const degradationCodes = new Set(degradations.map((item) => item.code))

  if (warningCodes.has('REQUIREMENT_COUNT_CONFLICT') || warningNames.has('数量矛盾')) {
    add('修改输入', '修正需求中的数量矛盾：总数与“其中 N 架/艘/辆…”必须一致')
  }
  if (warningNames.has('时间一致性') || degradationCodes.has('TIMED_EVENT_BEYOND_DURATION')) {
    add('修改输入', '调整动作时刻或仿真时长，使开火/动作时刻落在仿真窗口内')
  }
  if (detail.status === 'unsupported' || warningNames.has('能力边界')) {
    add('修改输入', '需求触及能力边界或不支持写法，请按当前能力边界调整输入或确认近似口径')
  }
  if (defaults.length) {
    add('修改输入', '如需精确定位、间距、航路或巡逻区，请在需求中明确坐标与尺寸；当前已按默认值补全并披露')
  }
  if (warnings.some((item) => item.name === '默认角色兜底')) {
    add('修改输入', '核对需求中的角色/型号写法，必要时改为目录内的角色或点名具体型号，避免触发默认角色兜底')
  }
  if (warnings.some((item) => item.name === '平台数量') && !suspects.length) {
    add('修改输入', '核对部署平台数量与原文是否一致，剔除重复或多余平台')
  }
  if (failReason) {
    add('修改输入', `按失败原因修改需求：${failReason}`)
  }
  if (failedChecks.length) {
    add('修改输入', `修复未通过的检查项：${failedChecks.map((item) => item.name).join('、')}`)
  }
  if (model && model.failedCalls > 0) {
    add(
      '检查配置',
      `检查模型服务与模型配置：本次运行有 ${model.failedCalls} 次模型调用失败（共 ${model.totalCalls} 次）`,
    )
  }
  if (missionFailed) {
    add('检查运行环境', '检查 AFSIM mission.exe、运行目录权限与磁盘空间（仿真未成功或存在运行错误）')
  }

  return {
    requirement: detail.requirement_text ?? '',
    status: detail.status ?? '',
    deliverable: Boolean(detail.deliverable),
    attempts: detail.attempts ?? 0,
    mode: detail.mode ?? '',
    format: detail.format ?? detail.chain ?? '',
    suspects,
    defaults,
    warnings,
    autoNotes,
    degradations,
    failReason,
    failedChecks,
    missionErrors,
    model,
    suggestions,
  }
}

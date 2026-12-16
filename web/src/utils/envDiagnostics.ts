// S2-1 环境诊断展示辅助：状态文案/样式、计数摘要，以及按白名单渲染脱敏配置摘要。
import type { EnvCheckItem, EnvCheckStatus } from '@/api/types'

export const ENV_STATUS_LABELS: Record<EnvCheckStatus, string> = {
  ok: '通过',
  warn: '提醒',
  fail: '失败',
}

export const ENV_STATUS_CLASSES: Record<EnvCheckStatus, string> = {
  ok: 'ok',
  warn: 'warn',
  fail: 'bad',
}

export function envStatusLabel(status: string | null | undefined): string {
  return ENV_STATUS_LABELS[(status || 'warn') as EnvCheckStatus] ?? '未知'
}

export function envStatusClass(status: string | null | undefined): string {
  return ENV_STATUS_CLASSES[(status || 'warn') as EnvCheckStatus] ?? 'warn'
}

export interface EnvCheckCounts {
  ok: number
  warn: number
  fail: number
  total: number
  text: string
}

export function envCheckSummary(checks: EnvCheckItem[]): EnvCheckCounts {
  const counts = { ok: 0, warn: 0, fail: 0 }
  for (const item of checks) {
    if (item.status === 'ok') counts.ok += 1
    else if (item.status === 'warn') counts.warn += 1
    else counts.fail += 1
  }
  return {
    ...counts,
    total: checks.length,
    text: `通过 ${counts.ok} · 提醒 ${counts.warn} · 失败 ${counts.fail}（共 ${checks.length} 项）`,
  }
}

export interface EnvConfigRow {
  key: string
  label: string
  value: string
}

// 仅展示白名单字段：即使后端意外多传 db_url / cesium_token 等键也不会渲染出来
const CONFIG_FIELDS: Array<[string, string]> = [
  ['project_root', '项目根目录'],
  ['afsim_home', 'AFSIM 目录'],
  ['afsim_bin', 'AFSIM bin 目录'],
  ['mission_exe', 'mission.exe'],
  ['python_executable', 'Python 解释器'],
  ['python_version', 'Python 版本'],
  ['ollama_host', 'Ollama 地址'],
  ['model_backend', '模型后端'],
  ['llm_model', '生成模型'],
  ['behavior_llm_model', '行为模型'],
  ['embed_model', '向量模型'],
  ['rag_backend', '检索后端'],
  ['corpus_root', '知识语料目录'],
  ['references_root', '参考资料目录'],
  ['rag_dir', 'RAG 数据目录'],
  ['chroma_dir', 'Chroma 目录'],
  ['corpus_collection', '语料集合'],
  ['workspace_root', '工作区目录'],
  ['runs_dir', '运行目录'],
  ['web_dist', '前端构建目录'],
  ['web_max_workers', '任务并发上限'],
  ['db_host', '数据库主机'],
  ['db_port', '数据库端口'],
  ['db_name', '数据库名'],
  ['db_user', '数据库用户'],
  ['db_configured', '数据库凭据'],
  ['cesium_token_configured', 'Cesium Token'],
]

function formatConfigValue(key: string, raw: unknown): string {
  if (raw === null || raw === undefined || raw === '') return '未设置'
  if (typeof raw === 'boolean') {
    if (key === 'db_configured') return raw ? '已配置' : '未配置'
    return raw ? '已配置' : '未配置'
  }
  return String(raw)
}

export function envConfigRows(config: Record<string, unknown> | null | undefined): EnvConfigRow[] {
  if (!config) return []
  const rows: EnvConfigRow[] = []
  for (const [key, label] of CONFIG_FIELDS) {
    if (!(key in config)) continue
    rows.push({ key, label, value: formatConfigValue(key, config[key]) })
  }
  return rows
}
// 常用模板纯函数：历史方案的旧 mode/format 投影到现行双模式枚举，名称清洗。
import type { Mode, OutputFormat, ScenarioTemplateCreate } from '@/api/types'

export const TEMPLATE_NAME_MAX = 80

export function templateMode(mode: string | null | undefined): Mode {
  return mode === 'tactic' ? 'tactic' : 'laydown'
}

export function templateFormat(format: string | null | undefined): OutputFormat {
  return format === 'blueprint' ? 'blueprint' : 'single'
}

export function templateName(name: string, fallback: string): string {
  const collapse = (value: string): string => (value || '').replace(/\s+/g, ' ').trim()
  const cleaned = collapse(name) || collapse(fallback) || '未命名模板'
  return cleaned.slice(0, TEMPLATE_NAME_MAX)
}

export interface ScenarioTemplateSource {
  title?: string | null
  requirement_text?: string | null
  mode?: string | null
  format?: string | null
  chain?: string | null
}

// 从历史方案生成模板草稿：历史 standard/pure/legacy 归并到 laydown，blueprint 原样保留
export function templateDraftFromScenario(
  source: ScenarioTemplateSource | null | undefined,
  name?: string,
): ScenarioTemplateCreate | null {
  const requirement = (source?.requirement_text || '').trim()
  if (!requirement) return null
  return {
    name: templateName(name ?? '', source?.title || requirement.slice(0, 24)),
    requirement,
    mode: templateMode(source?.mode),
    format: templateFormat(source?.format || source?.chain),
  }
}
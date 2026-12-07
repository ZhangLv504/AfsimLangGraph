// 仿真事件中文格式化：前端展示层统一口径（时间轴悬停、选中装备事件框共用）。
// 红线：actor/target 中的装备与平台实例名（如 red_fighter_1、blue_awacs）
// 一律原样保留英文原名，不翻译、不改写；武器名同样原样保留。
// 只有事件类型、传感器/通道名译为中文，白话句式在 describe* 中组装。

import type { EventItem, Platform } from '@/api/types'
import { matchesSelectedPlatform } from '@/utils/platform'

const EVENT_LABELS: Record<string, string> = {
  DETECTION: '探测',
  FIRE: '发射',
  HIT: '命中',
  MISS: '脱靶',
  KILL: '击毁',
  JAMMING: '干扰',
  MESSAGE: '通联',
  BM_ASSIGNMENT: '指配',
}

const CHANNEL_LABELS: Record<string, string> = {
  radar: '雷达',
  esm: '电子侦察',
  eoir: '光电',
  jammer: '干扰机',
  comm: '数据链',
}

/** 事件类型短标签；未知枚举原样回退。 */
export function eventLabel(eventType: string): string {
  return EVENT_LABELS[eventType] ?? eventType
}

/** 传感器/通道名轻量映射；未命中时原样保留。 */
export function channelLabel(raw: unknown): string {
  if (typeof raw !== 'string' || !raw.trim()) return ''
  return CHANNEL_LABELS[raw.trim().toLowerCase()] ?? raw
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

/** 内部名 → 显示名（机型有中文名时用中文）；缺省原样。 */
export type NameResolver = (name: string) => string
const identityName: NameResolver = (name) => name

function formatNumber(value: unknown): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10)
}

function missSuffix(event: EventItem): string {
  const dist = formatNumber(event.payload?.['miss_distance_m'])
  return dist === null ? '' : `（脱靶 ${dist}m）`
}

function jammingSuffix(event: EventItem): string {
  const parts: string[] = []
  const js = formatNumber(event.payload?.['js_db'])
  if (js !== null) parts.push(`J/S ${js}dB`)
  const range = formatNumber(event.payload?.['range_km'])
  if (range !== null) parts.push(`${range}km`)
  return parts.length ? `（${parts.join('，')}）` : ''
}

/** 全局客观句式：不带视角，详情见各事件类型分支（名称经显示名解析）。 */
export function describeEvent(
  event: EventItem,
  resolveName: NameResolver = identityName,
): string {
  const actorRaw = text(event.actor)
  const actor = actorRaw ? resolveName(actorRaw) : '—'
  const targetRaw = text(event.target)
  const target = targetRaw ? resolveName(targetRaw) : ''
  const payload = event.payload ?? {}
  switch (event.event_type) {
    case 'DETECTION': {
      const sensor = channelLabel(payload['sensor'])
      const who = target || '—'
      return sensor ? `${actor} 用${sensor}发现 ${who}` : `${actor} 发现 ${who}`
    }
    case 'FIRE': {
      const weapon = text(payload['weapon'])
      const firing = weapon ? `发射 ${weapon}` : '发射'
      return targetRaw && targetRaw !== '<NO-TARGET>'
        ? `${actor} 向 ${target} ${firing}`
        : `${actor} ${firing}`
    }
    case 'HIT':
      return `${actor} 命中 ${target || '—'}${missSuffix(event)}`
    case 'MISS':
      return `${actor} 未命中 ${target || '—'}${missSuffix(event)}`
    case 'KILL':
      return actorRaw
        ? `${actor} 击毁 ${target || '—'}`
        : `击毁 ${target || '—'}`
    case 'JAMMING':
      return `${actor} 压制 ${target || '—'}${jammingSuffix(event)}`
    case 'MESSAGE': {
      const system = channelLabel(payload['system'])
      const kind = text(payload['type']) || '消息'
      return system
        ? `${actor} 通过${system}发送${kind}`
        : `${actor} 发送${kind}`
    }
    case 'BM_ASSIGNMENT': {
      const assignedRaw = text(payload['assigned'])
      const assigned = assignedRaw ? resolveName(assignedRaw) : ''
      const who = target || '—'
      return assigned
        ? `${actor} 指配 ${assigned} 拦截 ${who}`
        : `${actor} 指配拦截 ${who}`
    }
    default:
      return target ? `${actor} ${event.event_type} ${target}` : `${actor} ${event.event_type}`
  }
}

const PASSIVE_LABELS: Record<string, string> = {
  DETECTION: '被探测',
  FIRE: '被攻击',
  HIT: '被命中',
  MISS: '躲过',
  KILL: '被击毁',
  JAMMING: '被干扰',
  BM_ASSIGNMENT: '被指配',
}

/** 选中装备是否处于被动方：不匹配 actor 且匹配 target（成员判定见 platform 工具）。 */
export function isPassiveForSelected(
  event: EventItem,
  declaration: Platform | null,
  selected: string,
): boolean {
  return (
    declaration !== null &&
    matchesSelectedPlatform(event.target, selected, declaration) &&
    !matchesSelectedPlatform(event.actor, selected, declaration)
  )
}

/** 事件短标签（可带选中视角）：被动方时用被动态标签。 */
export function eventLabelForSelected(
  event: EventItem,
  declaration: Platform | null,
  selected: string,
): string {
  if (isPassiveForSelected(event, declaration, selected)) {
    return PASSIVE_LABELS[event.event_type] ?? eventLabel(event.event_type)
  }
  return eventLabel(event.event_type)
}

/**
 * 选中装备视角的描述：被动方以「被 {actor} …」开头（如「被 red_fighter_1
 * 用雷达发现」），主动方沿用全局客观句式。
 */
export function describeEventForSelected(
  event: EventItem,
  declaration: Platform | null,
  selected: string,
  resolveName: NameResolver = identityName,
): string {
  if (!isPassiveForSelected(event, declaration, selected)) {
    return describeEvent(event, resolveName)
  }
  const actorRaw = text(event.actor)
  const actor = actorRaw ? resolveName(actorRaw) : '—'
  const payload = event.payload ?? {}
  switch (event.event_type) {
    case 'DETECTION': {
      const sensor = channelLabel(payload['sensor'])
      return sensor ? `被 ${actor} 用${sensor}发现` : `被 ${actor} 发现`
    }
    case 'FIRE': {
      const weapon = text(payload['weapon'])
      return weapon ? `被 ${actor} 用${weapon}攻击` : `被 ${actor} 攻击`
    }
    case 'HIT':
      return `被 ${actor} 命中${missSuffix(event)}`
    case 'MISS':
      return `躲过 ${actor} 的攻击${missSuffix(event)}`
    case 'KILL':
      return actorRaw ? `被 ${actor} 击毁` : '被击毁'
    case 'JAMMING':
      return `被 ${actor} 压制${jammingSuffix(event)}`
    case 'BM_ASSIGNMENT': {
      const assignedRaw = text(payload['assigned'])
      const assigned = assignedRaw ? resolveName(assignedRaw) : ''
      return assigned
        ? `被 ${actor} 指配 ${assigned} 拦截`
        : `被 ${actor} 指配拦截`
    }
    default:
      return describeEvent(event, resolveName)
  }
}

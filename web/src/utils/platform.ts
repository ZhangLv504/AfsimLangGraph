// 平台声明与实例的命名工具：后端 `laydown/build_ir/common.instance_names`
// 的口径是单实例用原名、多实例加序号，DB 明细的 count 已是展开后总数
// （含波次），前端按下表推导即可与地图实体 id（`plat-<实例名>`）对齐。

import type { Platform } from '@/api/types'

/** 声明展开后的实例名列表：count=1 时就是声明名本身。 */
export function instanceNames(platform: Platform): string[] {
  const total = Math.max(1, platform.count || 1)
  if (total === 1) return [platform.name]
  return Array.from({ length: total }, (_, index) => `${platform.name}_${index + 1}`)
}

/** 选中名 → 所属声明：先精确匹配，再按「声明_数字」取最长前缀匹配。 */
export function declarationFor(platforms: Platform[], selected: string): Platform | null {
  if (!selected) return null
  let best: Platform | null = null
  for (const platform of platforms) {
    if (selected === platform.name) return platform
    const prefix = `${platform.name}_`
    if (selected.startsWith(prefix) && /^\d+$/.test(selected.slice(prefix.length))) {
      if (!best || platform.name.length > best.name.length) best = platform
    }
  }
  return best
}

/**
 * 事件端点名是否属于当前选中对象：
 * 选中声明行时聚合其全部实例的事件；选中某个实例时只认该实例。
 */
export function matchesSelectedPlatform(
  name: string,
  selected: string,
  declaration: Platform | null,
): boolean {
  if (!name || !selected) return false
  if (declaration && selected === declaration.name) {
    return name === declaration.name || name.startsWith(`${declaration.name}_`)
  }
  return name === selected
}

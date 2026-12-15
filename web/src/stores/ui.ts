// 界面壳状态：左右抽屉、页签与图层菜单开关。与业务数据无关，便于组件复用。

import { defineStore } from 'pinia'
import { ref } from 'vue'

export type LeftTab = 'new' | 'history' | 'force'
export type RightTab = 'detail' | 'explain' | 'checks' | 'source'

export const useUiStore = defineStore('ui', () => {
  const leftTab = ref<LeftTab>('history')
  const rightTab = ref<RightTab>('detail')
  const leftOpen = ref(true)
  const rightOpen = ref(true)
  const layerMenuOpen = ref(false)
  // 并排对比：compareId 为第二画布加载的方案 id（不影响主画布的选中方案）
  const compareOpen = ref(false)
  const compareId = ref<number | null>(null)
  const toast = ref('')
  const toastKind = ref<'info' | 'error'>('info')

  let timer = 0

  function notify(text: string, kind: 'info' | 'error' = 'info'): void {
    toast.value = text
    toastKind.value = kind
    window.clearTimeout(timer)
    timer = window.setTimeout(() => {
      toast.value = ''
    }, 4200)
  }

  function toggleLeft(): void {
    leftOpen.value = !leftOpen.value
  }

  function toggleRight(): void {
    rightOpen.value = !rightOpen.value
  }

  function toggleCompare(): void {
    compareOpen.value = !compareOpen.value
  }

  function closeCompare(): void {
    compareOpen.value = false
  }

  return {
    leftTab,
    rightTab,
    leftOpen,
    rightOpen,
    layerMenuOpen,
    compareOpen,
    compareId,
    toast,
    toastKind,
    notify,
    toggleLeft,
    toggleRight,
    toggleCompare,
    closeCompare,
  }
})

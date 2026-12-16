// 常用模板状态：与历史方案、新建想定面板共享同一份服务端列表。
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/api/client'
import type { ScenarioTemplate, ScenarioTemplateCreate } from '@/api/types'

export const useTemplatesStore = defineStore('templates', () => {
  const items = ref<ScenarioTemplate[]>([])
  const loading = ref(false)
  const loaded = ref(false)
  const saving = ref(false)
  const error = ref('')

  function fail(cause: unknown): string {
    error.value = cause instanceof Error ? cause.message : String(cause)
    return error.value
  }

  async function load(force = false): Promise<void> {
    if (loading.value) return
    if (loaded.value && !force) return
    loading.value = true
    try {
      items.value = await api.listTemplates()
      loaded.value = true
      error.value = ''
    } catch (cause) {
      fail(cause)
    } finally {
      loading.value = false
    }
  }

  async function save(payload: ScenarioTemplateCreate): Promise<ScenarioTemplate | null> {
    if (saving.value) return null
    saving.value = true
    try {
      const saved = await api.saveTemplate(payload)
      items.value = [
        saved,
        ...items.value.filter((item) => item.id !== saved.id && item.name !== saved.name),
      ]
      error.value = ''
      return saved
    } catch (cause) {
      fail(cause)
      return null
    } finally {
      saving.value = false
    }
  }

  async function remove(id: string): Promise<boolean> {
    try {
      await api.deleteTemplate(id)
      items.value = items.value.filter((item) => item.id !== id)
      error.value = ''
      return true
    } catch (cause) {
      fail(cause)
      return false
    }
  }

  return { items, loading, loaded, saving, error, load, save, remove }
})
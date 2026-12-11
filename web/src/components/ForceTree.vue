<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Platform, PlatformDevice } from '@/api/types'
import { displayBaseName, displayInstanceName, instanceNames } from '@/utils/platform'
import DeviceList from '@/components/DeviceList.vue'
import { useCatalogStore } from '@/stores/catalog'
import { useScenarioStore } from '@/stores/scenario'
import { useSceneStore } from '@/stores/scene'
import { useUiStore } from '@/stores/ui'

const catalog = useCatalogStore()
const scenario = useScenarioStore()
const scene = useSceneStore()
const ui = useUiStore()

const DOMAIN_LABELS: Record<string, string> = {
  air: '空中',
  ground: '地面',
  surface: '水面',
  subsurface: '水下',
  space: '空间',
}

const keyword = ref('')

const grouped = computed(() => {
  const text = keyword.value.trim()
  const rows = scene.platforms.filter(
    (item) => !text || item.name.includes(text) || item.role.includes(text) || item.model.includes(text),
  )
  const bySide = new Map<string, Platform[]>()
  for (const item of rows) {
    const list = bySide.get(item.side) ?? []
    list.push(item)
    bySide.set(item.side, list)
  }
  return [...bySide.entries()].map(([side, platforms]) => ({
    side,
    label: catalog.sideLabel(side),
    color: catalog.sideColor(side),
    platforms,
    domains: Object.entries(
      platforms.reduce<Record<string, Platform[]>>((acc, item) => {
        ;(acc[item.domain] ??= []).push(item)
        return acc
      }, {}),
    ),
  }))
})

function select(platform: Platform): void {
  ui.rightTab = 'detail'
  ui.rightOpen = true
  scene.focus(platform.name)
  // 单实例声明行本身就是实例：点击同时展开其挂载设备子树
  if (platform.count <= 1) toggleInstance(platform.name)
}

/** 实例行：选中并飞行定位到该实例（声明行在多实例时没有对应地图实体），
 * 同时展开/收起该实例的挂载设备子树。 */
function selectInstance(name: string): void {
  ui.rightTab = 'detail'
  ui.rightOpen = true
  scene.focus(name)
  toggleInstance(name)
}

// 设备子树展开状态按实例/设备键独立记忆，切换方案不串扰（键含实例名）
const expandedInstances = ref<Record<string, boolean>>({})
const expandedDevices = ref<Record<string, boolean>>({})

function toggleInstance(name: string): void {
  expandedInstances.value = { ...expandedInstances.value, [name]: !expandedInstances.value[name] }
}

function toggleDevice(key: string): void {
  expandedDevices.value = { ...expandedDevices.value, [key]: !expandedDevices.value[key] }
}

function devicesFor(platform: Platform, instanceName: string): PlatformDevice[] {
  return platform.devices_by_instance?.[instanceName] ?? platform.devices ?? []
}

function hasDevices(platform: Platform, instanceName: string): boolean {
  return devicesFor(platform, instanceName).length > 0
}

function isDeclarationActive(platform: Platform): boolean {
  return (
    scene.selected === platform.name ||
    scene.selected.startsWith(`${platform.name}_`)
  )
}
</script>

<template>
  <div class="panel">
    <div class="head">
      <input v-model="keyword" class="input" placeholder="筛选平台 / 角色 / 机型" />
      <button class="btn" :disabled="!scene.platforms.length" @click="scene.focusAll()">
        全局视角
      </button>
    </div>

    <div class="summary muted">
      {{ scenario.current ? scenario.current.run_id : '未选择方案' }} ·
      {{ scene.platforms.length }} 项声明
    </div>

    <div v-if="!scene.platforms.length" class="empty">当前没有可展示的兵力</div>

    <div v-for="group in grouped" :key="group.side" class="side">
      <div class="side-head">
        <span class="dot" :style="{ background: group.color }"></span>
        <strong>{{ group.label }}</strong>
        <span class="muted">{{ group.platforms.length }}</span>
      </div>

      <div v-for="[domain, items] in group.domains" :key="domain" class="domain">
        <div class="domain-head muted">{{ DOMAIN_LABELS[domain] ?? domain }}</div>
        <ul class="items">
          <li v-for="platform in items" :key="platform.name" class="entry">
            <div
              class="item"
              :class="{ active: isDeclarationActive(platform) }"
              @click="select(platform)"
            >
              <span v-if="platform.count <= 1" class="chev">{{ expandedInstances[platform.name] ? '▾' : '▸' }}</span>
              <span class="dot sm" :style="{ background: group.color }"></span>
              <span class="name" :title="platform.name">{{ displayBaseName(platform) }}</span>
              <span v-if="platform.count > 1" class="count">×{{ platform.count }}</span>
              <span class="model muted">{{ platform.model || platform.role }}</span>
            </div>
            <DeviceList
              v-if="platform.count <= 1 && expandedInstances[platform.name]"
              :devices="devicesFor(platform, platform.name)"
              :instance-key="platform.name"
              :expanded="expandedDevices"
              @toggle="toggleDevice"
            />
            <ul v-if="platform.count > 1" class="instances">
              <li
                v-for="instance in instanceNames(platform)"
                :key="instance"
                class="entry"
              >
                <div
                  class="item instance"
                  :class="{ active: scene.selected === instance }"
                  @click="selectInstance(instance)"
                >
                  <span v-if="hasDevices(platform, instance)" class="chev">{{ expandedInstances[instance] ? '▾' : '▸' }}</span>
                  <span class="dot sm" :style="{ background: group.color }"></span>
                  <span class="name mono" :title="instance">{{ displayInstanceName(platform, instance) }}</span>
                </div>
                <DeviceList
                  v-if="expandedInstances[instance]"
                  :devices="devicesFor(platform, instance)"
                  :instance-key="instance"
                  :expanded="expandedDevices"
                  @toggle="toggleDevice"
                />
              </li>
            </ul>
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.head {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 6px;
}

.summary {
  font-size: 11.5px;
}

.side {
  border: 1px solid var(--border);
  border-radius: 9px;
  padding: 8px 10px;
  background: rgba(9, 16, 27, 0.6);
}

.side-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.domain {
  margin-bottom: 6px;
}

.domain-head {
  font-size: 10.5px;
  letter-spacing: 0.08em;
  margin: 4px 0 3px;
}

.items {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 6px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 12px;
}

.item:hover {
  background: rgba(120, 155, 195, 0.1);
}

.item.active {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px rgba(56, 189, 248, 0.4);
}

.chev {
  color: var(--muted);
  font-size: 10px;
  width: 10px;
  text-align: center;
  flex: none;
}

.dot.sm {
  width: 5px;
  height: 5px;
}

.name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.count {
  font-size: 10.5px;
  color: var(--accent);
}

.model {
  margin-left: auto;
  font-size: 10.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 40%;
}

.entry {
  list-style: none;
}

/* 实例行缩进在声明行之下，左边框示意隶属关系 */
.instances {
  list-style: none;
  margin: 2px 0 6px 14px;
  padding: 0 0 0 8px;
  border-left: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.item.instance {
  font-size: 11.5px;
  color: var(--muted);
}

.item.instance.active {
  color: var(--text);
}
</style>

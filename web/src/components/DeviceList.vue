<script setup lang="ts">
import type { PlatformDevice } from '@/api/types'

const props = defineProps<{
  devices: PlatformDevice[]
  instanceKey: string
  expanded: Record<string, boolean>
}>()

const emit = defineEmits<{ toggle: [key: string] }>()

const KIND_LABELS: Record<string, string> = {
  sensor: '传感器',
  comm: '通信',
  weapon: '武器',
  processor: '处理器',
  mover: '机动',
  equipment: '设备',
}

function deviceKey(device: PlatformDevice): string {
  return `${props.instanceKey}:${device.kind}:${device.slot}`
}

function typeLabel(device: PlatformDevice): string {
  if (device.base_type && device.base_type !== device.type) {
    return `${device.type} · ${device.base_type}`
  }
  return device.type
}
</script>

<template>
  <div v-if="devices.length" class="devices">
    <div v-for="device in devices" :key="deviceKey(device)" class="device-entry">
      <div
        class="item device"
        :class="{ active: expanded[deviceKey(device)] }"
        :title="`${device.slot} (${device.type || device.kind})`"
        @click="emit('toggle', deviceKey(device))"
      >
        <span class="chev">{{ expanded[deviceKey(device)] ? '▾' : '▸' }}</span>
        <span class="kind muted">{{ KIND_LABELS[device.kind] ?? device.kind }}</span>
        <span class="name mono">{{ device.slot }}</span>
        <span class="model muted">{{ typeLabel(device) }}</span>
      </div>
      <div v-if="expanded[deviceKey(device)]" class="props">
        <div v-if="!device.properties.length" class="muted prop-empty">无参数（空配置块）</div>
        <div v-for="prop in device.properties" :key="prop.name" class="prop">
          <span class="prop-name mono" :title="prop.name">{{ prop.name }}</span>
          <span class="prop-value mono" :title="prop.value">{{ prop.value || '—' }}</span>
        </div>
      </div>
    </div>
  </div>
  <div v-else class="muted empty-devices">无挂载设备记录</div>
</template>

<style scoped>
.devices {
  margin: 2px 0 6px 14px;
  padding: 0 0 0 8px;
  border-left: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.device-entry {
  list-style: none;
}

.item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 6px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 11.5px;
}

.item:hover {
  background: rgba(120, 155, 195, 0.1);
}

.item.active {
  background: var(--accent-soft);
}

.chev {
  color: var(--muted);
  font-size: 10px;
  width: 10px;
  text-align: center;
  flex: none;
}

.kind {
  flex: none;
  font-size: 10.5px;
}

.name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model {
  margin-left: auto;
  font-size: 10px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 55%;
}

.props {
  margin: 2px 0 4px 20px;
  padding: 4px 8px;
  border-left: 1px dashed var(--border);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.prop {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 11px;
}

.prop-name {
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.prop-value {
  text-align: right;
  word-break: break-all;
}

.prop-empty,
.empty-devices {
  font-size: 11px;
  padding: 2px 6px;
}
</style>

<script setup lang="ts">
import { computed } from 'vue'
import { useScenarioStore } from '@/stores/scenario'

const scenario = useScenarioStore()

const files = computed(() => scenario.artifacts)
const text = computed(() => scenario.sourceText)

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

async function open(name: string): Promise<void> {
  await scenario.openArtifact(name)
}
</script>

<template>
  <div class="panel">
    <div class="section-title">运行目录产物</div>
    <div class="files">
      <button
        v-for="file in files"
        :key="file.name"
        class="btn file"
        :class="{ active: scenario.sourceName === file.name }"
        :title="`${file.name} · ${size(file.size)}`"
        @click="open(file.name)"
      >
        <span class="mono">{{ file.name }}</span>
        <span class="muted">{{ size(file.size) }}</span>
      </button>
    </div>
    <div v-if="!files.length" class="empty">该运行目录没有可预览的文本产物</div>

    <template v-if="scenario.sourceName">
      <div class="section-title">{{ scenario.sourceName }}</div>
      <pre class="code scroll mono">{{ text }}</pre>
    </template>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.files {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.file {
  justify-content: space-between;
  font-size: 11.5px;
  padding: 5px 8px;
}

.file.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.code {
  max-height: 46vh;
  margin: 0;
  padding: 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(4, 9, 16, 0.9);
  white-space: pre-wrap;
  word-break: break-all;
  color: #cbd5e1;
}
</style>

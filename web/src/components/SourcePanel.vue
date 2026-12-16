<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import { useScenarioStore } from '@/stores/scenario'
import { useUiStore } from '@/stores/ui'
import { copyText } from '@/utils/clipboard'
import { packageFileName, saveBlob } from '@/utils/runPackage'

const scenario = useScenarioStore()
const ui = useUiStore()

const files = computed(() => scenario.artifacts)
const text = computed(() => scenario.sourceText)
const runDir = computed(() => (scenario.current?.run_dir || '').trim())
const packaging = ref(false)

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

async function open(name: string): Promise<void> {
  await scenario.openArtifact(name)
}

async function downloadPackage(): Promise<void> {
  const current = scenario.current
  if (!current || !runDir.value || packaging.value) return
  packaging.value = true
  try {
    const { blob, filename } = await api.downloadPackage(current.id)
    const targetName = packageFileName(filename || current.run_id)
    saveBlob(blob, targetName)
    ui.notify(`工程包已开始下载：${targetName}`)
  } catch (cause) {
    ui.notify(cause instanceof Error ? cause.message : String(cause), 'error')
  } finally {
    packaging.value = false
  }
}

async function copyRunDir(): Promise<void> {
  if (!runDir.value) return
  const ok = await copyText(runDir.value)
  ui.notify(
    ok ? '已复制运行目录路径' : '复制失败：请手动选择路径复制',
    ok ? 'info' : 'error',
  )
}
</script>

<template>
  <div class="panel">
    <div class="section-title">工程打包与运行目录</div>
    <div class="package-box">
      <div class="run-dir">
        <span class="k muted">运行目录</span>
        <span class="path mono" :title="runDir || '该方案没有关联运行目录'">
          {{ runDir || '（无运行目录）' }}
        </span>
      </div>
      <div class="actions">
        <button
          class="btn btn-primary"
          :disabled="!runDir || packaging"
          :title="runDir ? `下载 ${packageFileName(scenario.current?.run_id || '')}` : ''"
          @click="downloadPackage"
        >
          {{ packaging ? '打包中…' : '下载工程包' }}
        </button>
        <button
          class="btn"
          :disabled="!runDir"
          :title="runDir ? '复制运行目录路径' : ''"
          @click="copyRunDir"
        >
          复制运行目录路径
        </button>
      </div>
      <p class="hint muted">
        只读下载 zip：仅打包白名单文本产物（源码/配置/报告/日志），不含客户组件、仿真事件与二进制大文件。
      </p>
    </div>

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

.package-box {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 9px 10px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.run-dir {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.run-dir .k {
  font-size: 11px;
}

.run-dir .path {
  font-size: 11.5px;
  color: #cbd5e1;
  line-height: 1.5;
  word-break: break-all;
}

.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.actions .btn {
  font-size: 11.5px;
  padding: 5px 9px;
}

.hint {
  margin: 0;
  font-size: 11px;
  line-height: 1.55;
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

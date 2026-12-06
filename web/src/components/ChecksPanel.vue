<script setup lang="ts">
import { computed } from 'vue'
import { useScenarioStore } from '@/stores/scenario'

const scenario = useScenarioStore()

const checks = computed(() => scenario.current?.checks ?? [])
const passed = computed(() => checks.value.filter((item) => item.ok).length)
const failed = computed(() => checks.value.length - passed.value)

function tone(ok: boolean, severity: string): string {
  if (ok) return 'ok'
  return severity === 'warning' ? 'warn' : 'bad'
}
</script>

<template>
  <div class="panel">
    <div class="stats">
      <div class="stat"><b class="ok">{{ passed }}</b><span>通过</span></div>
      <div class="stat"><b :class="failed ? 'bad' : ''">{{ failed }}</b><span>未通过</span></div>
      <div class="stat"><b>{{ checks.length }}</b><span>总计</span></div>
    </div>

    <ul class="list">
      <li v-for="(item, index) in checks" :key="index" class="row" :class="tone(item.ok, item.severity)">
        <span class="mark">{{ item.ok ? '✓' : item.severity === 'warning' ? '!' : '✕' }}</span>
        <div class="content">
          <div class="name">{{ item.name }}</div>
          <div v-if="item.detail" class="detail">{{ item.detail }}</div>
        </div>
      </li>
    </ul>

    <div v-if="!checks.length" class="empty">该方案没有检查项记录</div>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.stats {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}

.stat {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 8px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.6);
}

.stat b {
  font-size: 16px;
}

.stat b.ok {
  color: #86efac;
}

.stat b.bad {
  color: #fca5a5;
}

.stat span {
  font-size: 10.5px;
  color: var(--muted);
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.row {
  display: flex;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: rgba(9, 16, 27, 0.55);
}

.row.ok {
  border-left: 3px solid var(--green);
}

.row.warn {
  border-left: 3px solid var(--warn);
}

.row.bad {
  border-left: 3px solid var(--danger);
}

.mark {
  width: 14px;
  text-align: center;
  font-weight: 700;
}

.row.ok .mark {
  color: #86efac;
}

.row.warn .mark {
  color: #fcd34d;
}

.row.bad .mark {
  color: #fca5a5;
}

.content {
  min-width: 0;
}

.name {
  font-size: 12px;
  font-weight: 600;
}

.detail {
  font-size: 11px;
  color: var(--muted);
  word-break: break-all;
  margin-top: 2px;
}
</style>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import type { RevisionSource } from '@/api/types'
import { fieldLabels, useDocuments } from '@/stores/documents'
import { useScenarioStore } from '@/stores/scenario'

const docs = useDocuments()
const scenario = useScenarioStore()
const dialog = ref<HTMLDialogElement>()
watch(() => docs.requestedRun, item => {
  if (!item) return
  docs.requestedRun = null
  dialog.value?.showModal()
  void docs.preview(item)
})
const source = computed(() => docs.history.find(r => r.revision_id === docs.from))
const status = computed(() => {
  if (docs.busy) return '处理中…'
  if (docs.latest) return '请核对改动'
  if (docs.tab === 'runs') return docs.dirty ? '请先保存草稿' : docs.notice || '显示关联时的状态与交付结果'
  if (docs.tab === 'history') return docs.dirty ? '请先处理未保存的草稿' : '恢复时会新增版本'
  if (docs.dirty) return docs.invalid || '关闭面板后草稿仍保留在本页'
  return docs.notice || (docs.base ? '已保存' : '仅保留在当前页面')
})
const fmt = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
})
const time = (value: string) => fmt.format(new Date(value))
function origin(row: RevisionSource) {
  if (!row.restored_from_id) return row.revision_no === 1 ? '创建' : '编辑'
  const original = docs.history.find(r => r.revision_id === row.restored_from_id)
  return original ? '恢复自 V' + original.revision_no : '恢复自 ' + row.restored_from_id.slice(0, 8)
}
function open() {
  dialog.value?.showModal()
  void docs.refresh()
}
function restore() {
  if (!source.value || docs.dirty) return
  if (window.confirm('将 V' + source.value.revision_no + ' 的内容恢复为新版本？原有版本会全部保留。')) {
    void docs.submit(source.value.revision_id)
  }
}
function guard(e: BeforeUnloadEvent) {
  e.preventDefault()
  e.returnValue = true
}
watch(() => docs.dirty || docs.busy, active => {
  if (active) window.addEventListener('beforeunload', guard)
  else window.removeEventListener('beforeunload', guard)
})
onUnmounted(() => window.removeEventListener('beforeunload', guard))
defineExpose({ open })
</script>

<template>
  <dialog ref="dialog" class="documents" aria-labelledby="docs-heading">
    <div class="frame">
      <header>
        <h2 id="docs-heading">方案文档</h2>
        <span class="muted caption">独立管理文档版本，不改动运行记录</span>
        <span class="spacer"></span>
        <button class="btn btn-ghost" :disabled="docs.busy" @click="docs.refresh()">
          {{ docs.offline ? '重新连接' : '刷新列表' }}
        </button>
        <button aria-label="关闭文档" class="close" @click="dialog?.close()">×</button>
      </header>
      <aside>
        <button class="btn new" :disabled="docs.busy" @click="docs.select(null)">＋ 新建文档</button>
        <div class="doc-list scroll">
          <p v-if="!docs.heads.length" class="muted">
            {{ docs.busy ? '正在加载…' : docs.offline ? '暂时无法读取列表' : '保存第一份文档后，会在这里显示。' }}
          </p>
          <button v-for="row in docs.heads" :key="row.document_id" class="item"
            :class="{ active: row.document_id === docs.base?.document_id }"
            :disabled="docs.busy" @click="docs.select(row.document_id)">
            <strong>{{ row.snapshot.title }}</strong>
            <span>V{{ row.revision_no }} · {{ time(row.created_at) }}</span>
          </button>
          <button v-if="docs.moreHeads" class="btn btn-ghost" :disabled="docs.busy"
            @click="docs.refresh(true)">加载更多文档</button>
        </div>
      </aside>
      <main>
        <nav aria-label="文档视图">
          <button :class="{ selected: docs.tab === 'edit' }" :disabled="docs.busy" @click="docs.tab = 'edit'">编辑</button>
          <button :class="{ selected: docs.tab === 'history' }" :disabled="!docs.base || docs.busy || !!docs.latest"
            @click="docs.showHistory()">版本历史</button>
          <button :class="{ selected: docs.tab === 'runs' }" :disabled="!docs.base || docs.busy || !!docs.latest"
            @click="docs.showRuns()">关联运行</button>
          <span class="spacer"></span>
          <span v-if="docs.base" class="chip">V{{ docs.base.revision_no }}</span>
          <span v-else class="muted">新文档</span>
          <span v-if="docs.dirty" class="warn">未保存</span>
        </nav>
        <div v-if="docs.offline || docs.error" class="alert" role="alert">
          {{ docs.error || '文档服务不可用，请重新连接。' }}
        </div>
        <section v-if="docs.latest" class="scroll body">
          <h3>已有新版本 V{{ docs.latest.revision_no }}</h3>
          <p class="muted">本页内容已保留。双方都修改的字段需要选择，其他改动会自动合并到草稿。</p>
          <div v-for="c in docs.conflicts" :key="c.key" class="change">
            <strong>{{ fieldLabels[c.key] }}</strong>
            <div class="pair">
              <label v-for="option in (['mine', 'latest'] as const)" :key="option" class="value">
                <span>
                  <input v-if="c.mineChanged && c.serverChanged" v-model="docs.choices[c.key]"
                    type="radio" :name="c.key" :value="option">
                  {{ option === 'mine' ? '我的草稿' : '最新版本' }}
                  {{ !(c.mineChanged && c.serverChanged) && (option === 'mine' ? c.mineChanged : c.serverChanged) ? ' · 将保留' : '' }}
                </span>
                <div>{{ Array.isArray(c[option]) ? c[option].join('、') || '（空）' : c[option] || '（空）' }}</div>
              </label>
            </div>
          </div>
          <p v-if="!docs.conflicts.length">可编辑字段与最新版本一致。</p>
        </section>
        <section v-else-if="docs.tab === 'edit'" class="body scroll">
          <fieldset :disabled="docs.busy">
            <div v-if="docs.origin" class="value">
              <span>复制来源 · 历史运行 #{{ docs.origin.scenario_id }}</span>
              <div>{{ docs.origin.run_id }}</div>
            </div>
            <label>文档标题
              <input v-model="docs.draft.title" class="input title" maxlength="200" placeholder="给这份文档起个名字">
            </label>
            <label>说明
              <textarea v-model="docs.draft.description" class="textarea" rows="3" maxlength="4000"
                placeholder="概述文档的用途与范围"></textarea>
            </label>
            <div>
              <label for="doc-tag">标签</label>
              <div class="tags">
                <button v-for="(item, i) in docs.draft.tags" :key="item" class="chip"
                  :aria-label="'移除标签 ' + item" @click="docs.draft.tags.splice(i, 1)">{{ item }} ×</button>
                <input id="doc-tag" v-model="docs.tag" maxlength="64" placeholder="输入后按回车添加"
                  @keydown.enter.prevent="!$event.isComposing && docs.addTag()">
                <button v-if="docs.tag.trim()" class="btn btn-ghost" @click="docs.addTag()">添加</button>
              </div>
            </div>
            <label>备注
              <textarea v-model="docs.draft.notes" class="textarea" rows="6" maxlength="20000"
                placeholder="记录决策、待办或修订原因"></textarea>
            </label>
            <label v-if="docs.requirement != null">原始需求 · 只读
              <textarea class="textarea" readonly :value="docs.requirement"></textarea>
            </label>
          </fieldset>
        </section>
        <section v-else-if="docs.tab === 'runs'" class="body scroll">
          <p v-if="!docs.requirement" class="muted">此版本缺少原始需求，无法核对运行。</p>
          <p v-else-if="!scenario.current" class="muted">请先在“历史方案”中选中一条运行，再返回这里登记关联。</p>
          <div v-else class="value">
            <span>当前选中的历史运行</span>
            <div>{{ scenario.current.run_id }}</div>
            <p>仅可登记原始需求一致的运行。复制文档不会自动关联运行。</p>
            <button class="btn" :disabled="docs.dirty || docs.offline || docs.busy"
              @click="docs.link({ scenario_id: scenario.current.id, run_id: scenario.current.run_id })">
              关联至 V{{ docs.base?.revision_no }}
            </button>
          </div>
          <h3>各版本的关联记录</h3>
          <p v-if="!docs.runs.length" class="muted">此文档暂无关联运行。</p>
          <div v-for="item in docs.runs" :key="item.run_id" class="value change">
            <span>V{{ item.revision_no }} · {{ time(item.linked_at) }} 关联 · {{ item.status }}
              · {{ item.deliverable ? '可交付' : '不可交付' }}{{ item.scenario_id == null ? ' · 历史索引已删除' : '' }}</span>
            <div>{{ item.run_id }}</div>
          </div>
          <button v-if="docs.moreRuns" class="btn btn-ghost" :disabled="docs.busy"
            @click="docs.showRuns(true)">加载更多运行</button>
        </section>
        <section v-else class="body scroll">
          <div class="pair">
            <label v-for="key in (['from','to'] as const)" :key="key">
              {{ key === 'from' ? '起始版本' : '对比版本' }}
              <select v-model="docs[key]" class="select" :disabled="docs.busy" @change="docs.compare()">
                <option v-for="row in docs.history" :key="row.revision_id" :value="row.revision_id">
                  V{{ row.revision_no }} · {{ time(row.created_at) }} · {{ origin(row) }}
                </option>
              </select>
            </label>
          </div>
          <button v-if="docs.moreHistory" class="btn btn-ghost" :disabled="docs.busy"
            @click="docs.showHistory(true)">加载更早版本</button>
          <template v-if="docs.diff">
            <h3>字段变化 <span class="muted">{{ docs.diff.changes.length }} 项</span></h3>
            <p v-if="!docs.diff.changes.length" class="muted">
              {{ docs.from === docs.to ? '选择两个不同版本即可比较。' : '这两个版本的内容一致。' }}
            </p>
            <div v-for="c in docs.diff.changes" :key="c.field" class="change">
              <strong>{{ fieldLabels[c.field] }}</strong>
              <div class="pair">
                <div v-for="key in (['before','after'] as const)" :key="key" class="value">
                  <span>V{{ (key === 'before' ? docs.diff.from_revision : docs.diff.to_revision).revision_no }}</span>
                  <div v-if="Array.isArray(c[key]) && c[key].length">
                    <span v-for="t in c[key]" :key="t" class="chip">{{ t }}</span>
                  </div>
                  <div v-else>{{ c[key]?.length ? c[key] : '（空）' }}</div>
                </div>
              </div>
            </div>
          </template>
          <details v-if="source" :key="docs.from">
            <summary>查看 V{{ source.revision_no }} 完整内容 · {{ source.author }}</summary>
            <div v-for="(label, key) in fieldLabels" :key="key" class="value">
              <span>{{ label }}</span>
              <div>{{ key === 'tags' ? source.snapshot.tags.join('、') || '（空）' : source.snapshot[key] || '（空）' }}</div>
            </div>
          </details>
        </section>
        <footer>
          <span role="status" class="muted">{{ status }}</span>
          <span class="spacer"></span>
          <template v-if="docs.latest">
            <button class="btn" :disabled="docs.busy" @click="docs.copy()">复制为新草稿</button>
            <button class="btn btn-primary" :disabled="!docs.readyToMerge || docs.busy" @click="docs.merge()">
              {{ docs.dirty ? '合并到草稿' : '载入最新版本' }}
            </button>
          </template>
          <template v-else-if="docs.tab === 'edit'">
            <button v-if="docs.base" class="btn" :disabled="docs.busy" @click="docs.copy()">复制为新草稿</button>
            <button class="btn btn-primary" :disabled="!docs.canSave" @click="docs.submit()">
              {{ docs.base ? '保存新版本' : '创建文档' }}
            </button>
          </template>
          <button v-else-if="docs.tab === 'history'" class="btn" :disabled="docs.dirty || docs.busy || docs.offline || !source || docs.from === docs.base?.revision_id"
            @click="restore">恢复 V{{ source?.revision_no }}</button>
        </footer>
      </main>
    </div>
  </dialog>
</template>

<style scoped>
.documents {
  width: min(1020px, 94vw);
  height: min(760px, 91dvh);
  max-width: 100vw;
  max-height: 100dvh;
  padding: 0;
  color: var(--text);
  background: var(--panel-solid);
  border: 1px solid var(--border-strong);
  border-radius: 14px;
  box-shadow: 0 24px 90px #0009;
}
.documents::backdrop { background: #010712ba; backdrop-filter: blur(4px); }
.frame {
  height: 100%;
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
  grid-template-rows: auto minmax(0, 1fr);
}
header, footer, nav { display: flex; align-items: center; gap: 12px; padding: 12px 22px; }
header { grid-column: 1 / -1; border-bottom: 1px solid var(--border); }
h2 { margin: 0; font-size: 17px; }
h3 { margin: 16px 0 8px; font-size: 15px; }
h3 span { font-size: 12px; margin-left: 6px; font-weight: 400; }
.spacer { flex: 1; }
.close, nav button, .item { background: transparent; border: 0; color: var(--muted); }
button, summary { cursor: pointer; }
button:disabled { cursor: default; }
.close { font-size: 23px; line-height: 1; }
.close:hover, nav button:hover:not(:disabled) { color: var(--text); }
aside, main { display: flex; flex-direction: column; min-height: 0; }
aside { background: #08101c; border-right: 1px solid var(--border); padding: 16px 12px 10px; }
.new { justify-content: center; color: var(--accent); padding: 9px; }
.doc-list { margin-top: 12px; }
.item { width: 100%; text-align: left; padding: 12px; border-radius: 7px; }
.item strong { display: block; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.item span { display: block; margin-top: 4px; font-size: 12px; }
.item:hover, .value { background: var(--panel-raised); }
.item.active { box-shadow: inset 3px 0 var(--accent); background: var(--accent-soft); }
.item.active strong, .selected, summary { color: var(--accent); }
nav { border-bottom: 1px solid var(--border); padding-block: 0; }
nav button { padding: 14px 4px; border-bottom: 2px solid transparent; }
nav button:disabled { opacity: .5; }
nav .selected { border-color: currentColor; }
.warn, .alert { color: #fdba74; }
.alert { padding: 10px 22px; background: #f59e0b12; overflow-wrap: anywhere; }
.body { flex: 1; padding: 20px 24px; }
fieldset { display: grid; gap: 16px; min-width: 0; border: 0; padding: 0; margin: 0; }
label { display: grid; gap: 6px; min-width: 0; color: #b6c8dd; }
.input, .textarea, .select { color: var(--text); min-width: 0; }
.title { font-size: 17px; font-weight: 600; }
.textarea { min-height: 72px; }
.tags { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; padding: 6px 9px;
  background: #060c15; border-radius: 8px; border: 1px solid var(--border); margin-top: 6px; }
.tags:focus-within { border-color: var(--accent); }
.tags input { flex: 1; min-width: 130px; border: 0; background: transparent; outline: 0; }
.tags .btn { padding: 2px 8px; }
.chip { overflow-wrap: anywhere; white-space: normal; }
footer { border-top: 1px solid var(--border); }
.pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.change { margin: 16px 0; }
.change strong { display: block; margin-bottom: 6px; }
.value { padding: 10px 12px; border-radius: 7px; border: 1px solid var(--border); }
.value > span { color: var(--muted); font-size: 12px; }
.value > div { margin-top: 6px; white-space: pre-wrap; overflow-wrap: anywhere; color: var(--text); }
.value:has(input:checked) { border-color: var(--accent); }
.value .chip { margin: 2px; }
details { border-top: 1px solid var(--border); margin-top: 18px; }
summary { padding: 12px 0; }
details .value { margin-bottom: 6px; }
@media (max-width: 720px) {
  .documents { width: 100vw; height: 100dvh; border-radius: 0; }
  .frame { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto auto minmax(0, 1fr); }
  .caption { display: none; }
  aside { flex-direction: row; padding: 6px; align-items: center; }
  .doc-list { margin: 0 0 0 6px; display: flex; align-items: center; min-width: 0; }
  .item { min-width: 142px; padding: 6px 10px; }
  .pair { grid-template-columns: minmax(0, 1fr); gap: 6px; }
  header, nav, .body, footer { padding-inline: 12px; gap: 6px; }
  nav { flex-wrap: wrap; }
  footer { flex-wrap: wrap; }
  footer [role=status] { width: 100%; }
}
</style>

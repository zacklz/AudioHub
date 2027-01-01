<template>
  <dialog ref="dialog" aria-labelledby="preview-title" @close="emit('close')" @click.self="dialog.close()">
    <div class="modal-panel">
      <header class="modal-header">
        <div>
          <h2 id="preview-title">修复预览</h2>
          <div class="small muted">{{ book.title }}</div>
        </div>
        <button class="btn btn-sm" autofocus @click="dialog.close()">关闭</button>
      </header>
      <div class="modal-body">
        <p class="notice">体检、试听和比对均为只读。补集需勾选章节并单独确认。</p>
        <p v-if="report.mode === 'filenames'" class="small">
          {{ report.reason }}。共 {{ report.checked }} 个音频文件，识别出 {{ report.numbered }} 个集号。
        </p>
        <p v-else class="small">按清单核对 {{ report.checked }} 集</p>
        <ChapterRepair v-if="groups.some(g => ['gap', 'missing', 'pending'].includes(g.kind))" :book="book" />
        <section v-for="(item, i) in groups" :key="i">
          <strong>{{ range(item) }}{{ item.message }}</strong>
          <div v-if="item.folder && item.folder !== '.'" class="small muted">{{ item.folder }}</div>
          <div v-if="item.file" class="filename">{{ visible(item.file) }}</div>
          <div v-for="file in item.files" :key="file" class="filename">{{ visible(file) }}</div>
          <div v-if="item.expected_size > 0" class="small muted">
            清单 {{ formatBytes(item.expected_size) }} · 实际 {{ formatBytes(item.size) }}
          </div>
          <div v-if="['short','size'].includes(item.kind) && item.file && item.index && (!item.folder || item.folder === '.')">
            <button v-if="playing !== i" class="btn btn-sm" @click="playing = i; listenError = false">试听本地音频</button>
            <audio v-else controls autoplay preload="none" :src="'/api/books/'+book.id+'/listen/'+item.index" @error="listenError = true"></audio>
            <p v-if="playing === i && listenError" role="alert">无法播放该音频，请重新体检或检查浏览器支持的格式。</p>
          </div>
          <p>{{ advice[item.kind] || '对照原始目录核实章节标识和排序。' }}</p>
        </section>
        <section v-if="report.matches?.length">
          <strong>已匹配 {{ report.matches.length }} 个名称有差异的文件</strong>
          <p>忽略隐藏字符并统一文字编码后，文件名唯一且大小一致。建议保留音频，核对后仅修正清单文件名。</p>
          <details>
            <summary>对照清单与实际文件名</summary>
            <div class="pair" v-for="(m, i) in report.matches" :key="i">
              <strong>第 {{ m.index }} 集 · {{ formatBytes(m.size) }}</strong>
              <div class="filename">清单　{{ visible(m.expected) }}</div>
              <div class="filename">文件　{{ visible(m.actual) }}</div>
            </div>
          </details>
        </section>
        <p v-if="!groups.length && !report.matches?.length">本次检查范围内未发现异常。</p>
      </div>
    </div>
  </dialog>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import ChapterRepair from './ChapterRepair.vue'
import { formatBytes } from '../api/client'

const props = defineProps({ report: { type: Object, required: true }, book: { type: Object, required: true } })
const emit = defineEmits(['close'])
const dialog = ref(null)
const playing = ref(null)
const listenError = ref(false)
onMounted(() => dialog.value.showModal())

const advice = {
  pending: '先查看是否已有暂停或失败的任务，核对磁盘后再决定是否继续。',
  missing: '按集号查找是否有改名的音频。确认缺失后，再从备份恢复或补齐。',
  short: '建议先试听，确认是否为片花、预告或过场，再决定是否替换。',
  gap: '核对分卷、番外和跳过的章节，确认连续编号的范围。',
  duplicate: '比对演播版本、分卷和时长，避免误删同集的不同版本。',
  shared_file: '检查这几集是否误用了同一个文件名。',
  size: '先试听并与原始文件比对。重新写入音频标签也可能改变大小。',
  symlink: '当前未跟随软链接，请确认音频实际存放位置。',
  ambiguous: '有多个可能的对应关系，需手动核对文件和集号。',
  unconfirmed: '文件名相似但缺少可靠的大小证据，建议先核对原文件。'
}

const groups = computed(() => {
  const result = []
  for (const issue of props.report.issues || []) {
    const last = result[result.length - 1]
    if (issue.kind === 'pending' && last?.kind === 'pending' && (last.end ?? last.index) + 1 === issue.index) {
      last.end = issue.index
    } else {
      result.push({ ...issue })
    }
  }
  return result
})

function range(item) {
  if (item.index == null) return ''
  return item.end > item.index
    ? `第 ${item.index}–${item.end} 集（共 ${item.end - item.index + 1} 集） · `
    : `第 ${item.index} 集 · `
}

function visible(name) {
  return name.replace(/\p{Cf}/gu, ch => '[U+' + ch.codePointAt(0).toString(16).toUpperCase().padStart(4, '0') + ']')
}
</script>

<style scoped>
dialog { border: 0; border-radius: 14px; color: var(--ink); background: var(--bg-elev); margin: auto; padding: 0; width: min(640px, 94vw); }
audio { display: block; width: 100%; margin-top: 10px; }
dialog::backdrop { background: rgba(15, 19, 25, .56); }
.modal-panel { max-height: 84vh; overflow-wrap: anywhere; }
h2 { font-size: 18px; margin: 0 0 4px; }
.notice { color: var(--info); background: var(--info-soft); padding: 10px 12px; border-radius: 8px; }
section, .pair { margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--border); }
p { margin: 6px 0; line-height: 1.6; }
summary { cursor: pointer; color: var(--brand); }
.filename { font-family: monospace; margin-top: 5px; font-size: 13px; white-space: pre-wrap; }
</style>

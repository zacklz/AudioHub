<template>
  <dialog ref="dlg" aria-labelledby="checkTitle" @close="$emit('close')" @click.self="dlg.close()">
    <div class="modal-panel">
      <div class="modal-header">
        <div><h2 id="checkTitle">音频检测</h2><span class="small muted">{{ book.title }}</span></div>
        <button class="btn btn-sm" @click="dlg.close()">关闭</button>
      </div>
      <div class="modal-body">
        <form v-if="!running" @submit.prevent="begin">
          <div class="modes">
            <label v-for="m in modes" :key="m.id" :class="{ active: mode === m.id }">
              <input type="radio" v-model="mode" :value="m.id" /> <b>{{ m.name }}</b>
              <span class="small">{{ m.desc }}</span>
            </label>
          </div>
          <div class="range">
            <label>起始编号<input v-model.number="first" type="number" min="1" max="9999999" placeholder="全书" /></label>
            <label>结束编号<input v-model.number="last" type="number" min="1" max="9999999" placeholder="全书" /></label>
          </div>
          <p class="muted small">留空检测全书。指定范围时按各目录的文件名前缀筛选。仅缓存检测结果，不更改音频或清单。</p>
          <p v-if="mode === 'deep'" class="small">完整解码耗时较长，建议先试查少量文件。重复检测仅比较本次范围内字节完全相同的文件。</p>
          <button class="btn btn-primary" :disabled="busy || !loaded">开始{{ mode === 'deep' ? '深度' : '标准' }}检测</button>
        </form>
        <p v-if="error" role="alert">{{ error }} <button class="btn btn-sm" @click="refresh">重新查询</button></p>
        <section v-if="running || (job.id && job.book_id === book.id)" aria-live="polite">
          <strong>{{ job.title }} · {{ job.mode === 'deep' ? '深度' : '标准' }} · {{ labels[job.status] }}</strong>
          <progress :value="job.checked" :max="job.total || 1"></progress>
          <div>已查 {{ job.checked }} / {{ job.total }}　复用 {{ job.cached }}　需核对 {{ job.issue_count }}</div>
          <p v-if="job.message">{{ job.message }}</p>
          <p v-if="running" class="small muted">一次只检测一本书。关闭窗口后继续运行，可从「音频检测」查看进度。</p>
          <button v-if="running" class="btn btn-sm" :disabled="busy" @click="cancel">停止检测</button>
          <p v-if="job.status === 'done' && !job.issue_count">未发现异常。无法据此确认内容或首尾章节齐全。</p>
          <p v-if="job.issue_count > job.issues.length">仅显示前 {{ job.issues.length }} 条，请缩小范围继续查看。</p>
          <article v-for="item in job.issues" :key="item.file">
            <b>{{ item.file }}</b>
            <div class="small muted" v-if="item.codec">{{ item.codec }} · {{ item.duration || '未知' }} 秒</div>
            <div v-for="msg in item.errors" :key="msg">{{ msg }}</div>
          </article>
        </section>
      </div>
    </div>
  </dialog>
</template>
<script setup>
import { onMounted, onBeforeUnmount, ref, computed } from 'vue'
import { api } from '../api/client'
const props = defineProps({ book: { type: Object, required: true } })
defineEmits(['close'])
const modes = [
  { id: 'standard', name: '标准检测', desc: '检查音轨、格式、时长与清单差异。' },
  { id: 'deep', name: '深度检测', desc: '加做完整解码、截断检查和文件查重。' }
]
const labels = { running: '检测中', done: '已完成', cancelled: '已停止', error: '检测失败' }
const dlg = ref(null), mode = ref('standard'), first = ref(''), last = ref('')
const job = ref({}), busy = ref(false), error = ref(''), loaded = ref(false)
const running = computed(() => job.value.status === 'running')
const endpoint = '/api/books/audio-check'
let timer, closed = false
function poll() {
  clearTimeout(timer)
  if (!closed && running.value) timer = setTimeout(refresh, 1800)
}
async function refresh() {
  try {
    const result = await api.get(endpoint)
    if (!busy.value) job.value = result
    loaded.value = true
    error.value = ''
  } catch (e) { error.value = e.message }
  poll()
}
async function begin() {
  if ((first.value === '') !== (last.value === '') || first.value > last.value) {
    error.value = '请填写完整的起止编号，或全部留空。'
    return
  }
  busy.value = true
  error.value = ''
  try {
    job.value = await api.post('/api/books/' + props.book.id + '/audio-check', {
      mode: mode.value, first: first.value || null, last: last.value || null
    })
  } catch (e) { error.value = e.message }
  finally { busy.value = false; poll() }
}
async function cancel() {
  busy.value = true
  try { await api.post(endpoint + '/' + job.value.id + '/cancel', {}) }
  catch (e) { error.value = e.message }
  finally { busy.value = false; await refresh() }
}
onMounted(() => { dlg.value.showModal(); refresh() })
onBeforeUnmount(() => { closed = true; clearTimeout(timer) })
</script>
<style scoped>
dialog { margin:auto; padding:0; background:var(--bg-elev); color:var(--ink); width:min(94vw,590px); border:none; border-radius:16px; }
dialog::backdrop { background:rgba(15,19,25,.54) }
h2 { margin:0 0 4px; font-size:18px }
.modal-panel { max-height:85vh; overflow-wrap:anywhere }
.range,.modes { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin-bottom:12px }
.modes label { border:1px solid var(--border); border-radius:10px; padding:12px; cursor:pointer }
.modes label.active { background:var(--info-soft); border-color:var(--info) }
.modes span { display:block; margin-top:6px }
input[type=radio] { width:auto; accent-color:var(--brand) }
input[type=number] { display:block; box-sizing:border-box; width:100%; margin-top:6px; padding:8px; color:inherit; background:transparent; border-radius:8px; border:1px solid var(--border) }
section,article { margin:16px 0 0; padding-top:12px; border-top:1px solid var(--border); line-height:1.6 }
progress { width:100%; accent-color:var(--brand); margin:10px 0 }
[role=alert],article div:last-child { color:var(--err) }
</style>

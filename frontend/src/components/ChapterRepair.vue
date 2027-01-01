<template>
  <div class="repair">
    <h3>核对原书目录</h3>
    <p class="small muted">仅在点击比对后查询平台。编号按目录顺序排列，可能与正文集号不同。</p>
    <template v-if="bound">
      <button class="btn btn-sm" :disabled="busy || !!task" @click="compare(book.source, book.album_id)">
        比对{{ sourceLabel(book.source) }}目录 · {{ book.album_id }}
      </button>
    </template>
    <template v-else>
      <p class="small">临时选择同一演播版本，不改变书目绑定或订阅。</p>
      <form class="lookup" @submit.prevent="search">
        <input v-model.trim="query" aria-label="书名与演播者" required :disabled="!!busy || !!task" />
        <button class="btn btn-sm" :disabled="!!busy || !!task">查找专辑</button>
      </form>
      <div v-if="albums.length" class="lookup">
        <select v-model="choice" aria-label="选择演播版本" :disabled="!!busy || !!task" @change="reset">
          <option disabled value="">请选择演播版本</option>
          <option v-for="(a, i) in albums" :key="a.source + a.id" :value="i">
            {{ sourceLabel(a.source) }} · {{ a.title }} · {{ a.narrator }} {{ a.episode_count ? '· '+a.episode_count+' 条' : '' }}
          </option>
        </select>
        <button class="btn btn-sm" :disabled="choice === '' || !!busy || !!task"
          @click="compare(albums[choice].source, albums[choice].id)">比对目录</button>
      </div>
    </template>
    <p v-if="busy" role="status">{{ busy }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="plan">
      <p><strong>{{ plan.title }}</strong> · {{ sourceLabel(plan.source) }} {{ plan.album_id }}</p>
      <p class="small">平台 {{ plan.total }} 条 · 本地 {{ plan.local_count }} 条中，{{ plan.matched }} 条{{ plan.mode === 'manifest' ? '章节标识一致' : '编号和标题吻合' }}</p>
      <p v-if="plan.blocked">{{ plan.blocked }}</p>
      <p v-else-if="task" role="status">已创建 {{ task.count }} 集补集任务 · <RouterLink :to="'/tasks/'+task.task_id">查看进度</RouterLink></p>
      <p v-else-if="!plan.candidates.length">本次未找到能安全补集的缺口。新增章节请通过追更检查。</p>
      <template v-else>
        <div class="bar">
          <strong>可补 {{ plan.candidates.length }} 条 · 已选 {{ selected.length }}</strong>
          <button class="btn btn-sm" :disabled="!!busy" @click="toggle">{{ selected.length ? '清空' : plan.candidates.length > 100 ? '选前 100 条' : '全选' }}</button>
        </div>
        <div class="tracks">
          <label v-for="r in plan.candidates" :key="r.id">
            <input type="checkbox" v-model="selected" :value="r.index" :disabled="!!busy || (selected.length >= 100 && !selected.includes(r.index))" />
            <span><b>#{{ r.index }}</b>　{{ r.title }}<small>{{ r.evidence }}{{ r.is_paid ? ' · 需平台权限' : '' }}</small></span>
          </label>
        </div>
        <p class="small muted">仅补勾选的缺集，每次最多 100 条。不覆盖现有音频，不更改跳集设置。</p>
        <button class="btn btn-primary" :disabled="!selected.length || !!busy" @click="submit">补下所选 {{ selected.length }} 集</button>
      </template>
    </template>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { api, sourceLabel } from '../api/client'

const props = defineProps({ book: { type: Object, required: true } })
const { book } = props
const bound = !!book.album_id && book.source !== 'local'
const query = ref([book.title, book.narrator?.replace(/演播$/, '')].filter(Boolean).join(' '))
const albums = ref([])
const choice = ref('')
const plan = ref(null)
const selected = ref([])
const busy = ref('')
const error = ref('')
const task = ref(null)
const base = '/api/books/' + book.id

function reset() {
  plan.value = null
  selected.value = []
  error.value = ''
}

async function search() {
  if (!query.value || busy.value || task.value) return
  reset()
  albums.value = []
  choice.value = ''
  busy.value = '正在查找演播版本…'
  try {
    const result = await api.get('/api/search?src=all&q=' + encodeURIComponent(query.value))
    albums.value = result.results || []
    if (!albums.value.length) error.value = '未找到专辑，请调整书名或演播者后重试。'
  } catch (e) { error.value = e.message } finally { busy.value = '' }
}

async function compare(source, albumId) {
  reset()
  busy.value = '正在读取平台目录，长篇书籍可能需要一分钟…'
  try {
    plan.value = await api.get(base + '/compare?' + new URLSearchParams({ source, album_id: albumId }))
  } catch (e) { error.value = e.message } finally { busy.value = '' }
}

function toggle() {
  selected.value = selected.value.length ? [] : plan.value.candidates.slice(0, 100).map(r => r.index)
}

async function submit() {
  if (!selected.value.length || busy.value || task.value) return
  const { source, album_id, title, candidates } = plan.value
  const selection = candidates.filter(r => selected.value.includes(r.index)).map(({ id, index, title }) => ({ id, index, title }))
  if (!window.confirm('确认从「' + title + '」补下 ' + selection.length + ' 集？将写入《' + book.title + '》目录，可能消耗平台额度。')) return
  busy.value = '正在复核所选章节，请稍候…'
  error.value = ''
  try {
    task.value = await api.post(base + '/repair', { source, album_id, selection })
  } catch (e) { error.value = e.message } finally { busy.value = '' }
}
</script>

<style scoped>
.repair { padding: 14px; margin: 14px 0; border: 1px solid var(--border); border-radius: 12px; }
h3 { font-size: 16px; margin: 0; }
p { margin: 8px 0; line-height: 1.6; }
.lookup, .bar, label { display: flex; gap: 8px; align-items: center; margin-top: 8px; }
.lookup input, select { min-width: 0; flex: 1; width: 0; padding: 7px; color: inherit; background: var(--bg-elev); border: 1px solid var(--border); border-radius: 6px; }
.bar { justify-content: space-between; flex-wrap: wrap; }
.tracks { max-height: 26vh; overflow: auto; overscroll-behavior: contain; margin: 8px 0; }
label { margin: 0; padding: 9px 2px; cursor: pointer; border-bottom: 1px solid var(--border); }
label:has(:checked) { background: var(--info-soft); }
input[type=checkbox] { width: 17px; height: 17px; flex: none; accent-color: var(--brand); }
b, a { color: var(--brand); }
small { display: block; margin-top: 4px; color: var(--muted); }
[role=alert] { color: var(--err); }
</style>

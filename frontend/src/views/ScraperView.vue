<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">文件管理</h1>
        <p class="page-subtitle">浏览本地有声书目录，支持刮削元数据、硬链接 / 移动 / 复制 / 原地整理及可选转码 MP3</p>
      </div>
      <div class="btn-row">
        <button v-if="scanned" class="btn" @click="resetSelection">重新选目录</button>
        <button class="btn" @click="browse(browseData.current_rel)">刷新目录</button>
      </div>
    </div>

    <!-- Running async job progress banner -->
    <div v-if="activeJob && activeJob.status === 'running'" class="card mb-3" style="padding:12px 16px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px">
        <strong>
          {{ activeJob.transcode_mp3 ? '转码并整理中' : '整理中' }}：《{{ activeJob.title }}》（{{ modeLabel(activeJob.mode) }}）
        </strong>
        <span class="small muted">{{ activeJob.done }} / {{ activeJob.total }} 集</span>
      </div>
      <div class="progress-track">
        <div
          class="progress-fill ok"
          :style="{ width: Math.min(100, (activeJob.done / Math.max(1, activeJob.total)) * 100) + '%' }"
        />
      </div>
      <div v-if="activeJob.current_file" class="small muted mt-2">当前处理：{{ activeJob.current_file }}</div>
    </div>

    <div v-if="execResult" class="banner banner-ok mb-3">
      整理完成：<strong>{{ execResult.target_folder }}</strong>（模式：{{ modeLabel(execResult.mode) }}，共处理
      <strong>{{ execResult.processed_count }}</strong> 集<template v-if="execResult.transcoded_count">，转码 MP3 {{ execResult.transcoded_count }} 集</template><template v-if="execResult.tagged_count">，写入标签 {{ execResult.tagged_count }} 集</template>）
      <span v-if="execResult.transcode_warning"> · {{ execResult.transcode_warning }}</span>
      <span v-if="execResult.tags_skipped_for_hardlink"> · 硬链接文件已跳过修改标签以保种</span>
      <router-link to="/subscriptions" class="small" style="margin-left:10px;text-decoration:underline">查看书库追更 →</router-link>
    </div>

    <!-- Step 1: Browse local directory -->
    <div v-if="!scanned" class="card">
      <div class="card-title">
        <span>第一步：选择待整理的本地目录</span>
        <div class="btn-row">
          <button
            v-for="sc in browseData.shortcuts || []"
            :key="sc.label"
            class="btn btn-sm"
            :class="browseData.current_rel === sc.rel_path ? 'btn-primary' : ''"
            @click="browse(sc.rel_path)"
          >
            {{ sc.label }}
          </button>
        </div>
      </div>

      <div class="banner banner-info mb-3" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
        <div>
          当前位置：<code>{{ browseData.media_root }}{{ browseData.current_rel ? '/' + browseData.current_rel : '' }}</code>
          <span v-if="browseData.is_pt_protected" class="badge badge-warn" style="margin-left:8px">PT 保种只读保护</span>
        </div>
        <div class="btn-row">
          <button v-if="browseData.parent_rel !== null" class="btn btn-sm" @click="browse(browseData.parent_rel)">
            ↑ 返回上级
          </button>
          <button
            v-if="browseData.current_rel && browseData.current_audio_count > 0"
            class="btn btn-sm btn-primary"
            :disabled="scanning"
            @click="scanFolder(browseData.current_rel)"
          >
            {{ scanning ? '扫描中…' : `整理当前目录（${browseData.current_audio_count} 音频）` }}
          </button>
        </div>
      </div>

      <div v-if="browsing" class="empty-state">读取目录中…</div>
      <div v-else-if="!(browseData.entries || []).length" class="empty-state">该目录下没有子文件夹</div>
      <div v-else class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>目录名</th>
              <th>音频文件</th>
              <th>体积</th>
              <th>属性</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="ent in browseData.entries" :key="ent.rel_path">
              <td>
                <strong>{{ ent.name }}</strong>
              </td>
              <td class="small">{{ ent.audio_count }} 个</td>
              <td class="small">{{ formatBytes(ent.size_bytes) }}</td>
              <td>
                <span v-if="ent.is_library_root" class="badge badge-brand">正式听书库</span>
                <span v-else-if="ent.is_pt_protected" class="badge badge-warn">PT 只读</span>
                <span v-else-if="ent.same_fs_as_library" class="badge badge-ok">同卷</span>
                <span v-else class="badge badge-muted">跨卷</span>
              </td>
              <td style="white-space:nowrap">
                <div class="btn-row" style="flex-wrap:nowrap;gap:6px">
                  <button v-if="ent.has_subdirs || ent.is_library_root" class="btn btn-sm" @click="browse(ent.rel_path)">
                    进入目录
                  </button>
                  <button
                    v-if="!ent.is_library_root && ent.audio_count > 0"
                    class="btn btn-sm btn-primary"
                    :disabled="scanning"
                    @click="scanFolder(ent.rel_path)"
                  >
                    刮削整理
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Step 2 & 3: Metadata Scrape + Mode & File Preview -->
    <template v-else>
      <div class="grid-2">
        <!-- Left: Online Metadata Search -->
        <div class="card" style="margin-top:0">
          <div class="card-title">
            <span>第二步：联网刮削元数据（可选）</span>
            <span class="small muted">源：{{ scanned.folder_name }}</span>
          </div>
          <div style="display:flex;gap:8px;margin-bottom:12px">
            <input
              v-model="matchKeyword"
              class="input"
              placeholder="输入书名搜索喜马拉雅 / QQ / 酷我元数据"
              @keyup.enter="searchMatch"
            />
            <button class="btn btn-primary" style="flex-shrink:0" :disabled="matching" @click="searchMatch">
              {{ matching ? '搜索中…' : '联网匹配' }}
            </button>
          </div>

          <div v-if="!matchCandidates.length && !matching" class="empty-state" style="padding:20px">
            点击「联网匹配」自动获取封面、简介、作者、演播与年份，或直接在右侧手动填写
          </div>

          <div v-else style="display:flex;flex-direction:column;gap:8px;max-height:380px;overflow-y:auto">
            <div
              v-for="c in matchCandidates"
              :key="`${c.source}:${c.id}`"
              style="display:flex;gap:10px;align-items:center;padding:8px 10px;border:1px solid var(--border);border-radius:10px"
            >
              <img
                v-if="c.cover_url"
                :src="c.cover_url"
                alt=""
                style="width:44px;height:44px;border-radius:6px;object-fit:cover;flex-shrink:0"
              />
              <div style="flex:1;min-width:0">
                <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                  {{ c.clean_title || c.title }}
                </div>
                <div class="small muted">
                  <span class="badge badge-info" style="margin-right:4px">{{ sourceLabel(c.source) }}</span>
                  {{ c.narrator || '未知演播' }} · {{ c.episode_count || '?' }} 集
                </div>
              </div>
              <button class="btn btn-sm btn-primary" :disabled="loadingDetail" @click="applyCandidate(c)">
                选用
              </button>
            </div>
          </div>
        </div>

        <!-- Right: Editable Metadata + Transfer Mode -->
        <div class="card" style="margin-top:0">
          <div class="card-title">
            <span>第三步：确认信息与整理方式</span>
            <div class="btn-row" style="gap:6px">
              <span v-if="scanned.is_in_library" class="badge badge-info">原地重新刮削</span>
              <span v-if="scanned.has_existing_scrape" class="badge badge-warn">已有刮削数据</span>
              <span v-if="scanned.is_pt_protected" class="badge badge-warn">PT 保种只读源</span>
            </div>
          </div>

          <div v-if="scanned.has_existing_scrape" class="banner banner-warn mb-3 small">
            本地已有刮削数据（{{ (scanned.existing_scrape_files || []).join(' / ') }}），确认执行后将覆盖现有元数据与命名。
          </div>

          <div class="form-grid">
            <div class="field">
              <label>书名 *</label>
              <input v-model="meta.title" class="input" placeholder="整理后的干净书名" />
            </div>
            <div class="field">
              <label>演播者</label>
              <input v-model="meta.narrator" class="input" placeholder="例如：头陀渊" />
            </div>
            <div class="field">
              <label>原著作者</label>
              <input v-model="meta.author" class="input" placeholder="可选" />
            </div>
            <div class="field">
              <label>发行年份</label>
              <input v-model="meta.pub_year" class="input" placeholder="如 2024" />
            </div>
          </div>

          <div class="field mt-2">
            <label>封面图 URL</label>
            <div style="display:flex;gap:8px;align-items:center">
              <input v-model="meta.cover_url" class="input" placeholder="留空则沿用源目录 cover.jpg" />
              <img
                v-if="meta.cover_url"
                :src="meta.cover_url"
                alt=""
                style="width:36px;height:36px;border-radius:6px;object-fit:cover;flex-shrink:0"
              />
            </div>
          </div>

          <div class="field mt-2">
            <label>简介</label>
            <textarea v-model="meta.intro" class="textarea" rows="3" placeholder="可选" />
          </div>

          <div class="field mt-3">
            <label>整理方式</label>
            <div class="btn-row">
              <button
                v-if="scanned.allowed_modes.includes('inplace')"
                type="button"
                class="btn btn-sm btn-primary"
                @click="mode = 'inplace'"
              >
                原地覆盖整理
              </button>
              <template v-else>
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="mode === 'hardlink' ? 'btn-primary' : ''"
                  :disabled="!scanned.allowed_modes.includes('hardlink')"
                  @click="setMode('hardlink')"
                >
                  硬链接
                </button>
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="mode === 'move' ? 'btn-primary' : ''"
                  :disabled="!scanned.allowed_modes.includes('move')"
                  :title="scanned.is_pt_protected ? 'PT 目录禁止移动' : ''"
                  @click="setMode('move')"
                >
                  移动
                </button>
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="mode === 'copy' ? 'btn-primary' : ''"
                  @click="setMode('copy')"
                >
                  复制
                </button>
              </template>
            </div>
          </div>

          <label class="checkbox-row mt-2 small">
            <input type="checkbox" v-model="embedTags" :disabled="mode === 'hardlink' || scanned.has_hardlinks" />
            <span>
              写入音轨标签与封面
              <span v-if="mode === 'hardlink' || scanned.has_hardlinks" class="muted">（含硬链接，自动跳过以保种）</span>
            </span>
          </label>

          <label class="checkbox-row mt-2 small">
            <input
              type="checkbox"
              v-model="transcodeMp3"
              :disabled="mode === 'hardlink' || scanned.ffmpeg_available === false"
            />
            <span>
              非 MP3 转为 MP3
              <span v-if="mode === 'hardlink'" class="muted">（硬链接不可转码，请切复制/移动）</span>
              <span v-else-if="scanned.ffmpeg_available === false" class="muted">（未检测到 ffmpeg）</span>
              <span v-else-if="selectedNonMp3Count > 0" class="muted">（待转 {{ selectedNonMp3Count }} 集，已是 MP3 自动跳过）</span>
              <span v-else class="muted">（所选全部已是 MP3）</span>
            </span>
          </label>
        </div>
      </div>

      <!-- File list preview -->
      <div class="card mt-4">
        <div class="card-title">
          <span>音频集文件预览（已选 {{ selectedFiles.length }} / {{ scanned.files.length }} 集 · {{ formatBytes(scanned.total_bytes) }}）</span>
          <div class="btn-row">
            <button class="btn btn-sm" @click="selectAllFiles(true)">全选</button>
            <button class="btn btn-sm" @click="excludeSkipCandidates">自动排除疑似片花</button>
            <button class="btn btn-primary" :disabled="executing || !selectedFiles.length || !meta.title.trim()" @click="openConfirmModal(false)">
              {{ executing ? '刮削整理中…' : `开始刮削整理（${modeLabel(mode)}）` }}
            </button>
          </div>
        </div>

        <div class="table-wrap" style="max-height:380px;overflow-y:auto">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:40px">保留</th>
                <th style="width:70px">新集号</th>
                <th>源文件名</th>
                <th>整理后标题（可编辑）</th>
                <th style="width:90px">体积</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="f in scanned.files" :key="f.rel_path">
                <td><input type="checkbox" v-model="f.selected" /></td>
                <td class="small">{{ f.selected ? `#${selectedRank(f)}` : '-' }}</td>
                <td class="small muted" style="word-break:break-all">
                  {{ f.rel_path }}
                  <span v-if="f.skip_candidate" class="badge badge-warn" style="margin-left:4px">疑似片花</span>
                </td>
                <td><input v-model="f.clean_title" class="input" style="padding:4px 8px;font-size:13px" /></td>
                <td class="small">{{ formatBytes(f.size_bytes) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>

    <!-- Scrape / Overwrite Confirmation Modal -->
    <div v-if="confirmModal.open" class="modal-backdrop" @click.self="confirmModal.open = false">
      <div class="modal-panel" style="max-width:480px">
        <div class="modal-header">
          <strong>{{ confirmModal.isOverwrite ? '本地已有刮削数据，是否重新刮削？' : '确认开始刮削整理' }}</strong>
          <button class="btn btn-sm" :disabled="executing" @click="confirmModal.open = false">关闭</button>
        </div>
        <div class="modal-body">
          <div v-if="confirmModal.isOverwrite" class="banner banner-warn mb-3 small">
            {{ confirmModal.warningText }}
          </div>
          <div class="small" style="display:flex;flex-direction:column;gap:6px">
            <div><strong>书名：</strong>{{ meta.title }}</div>
            <div v-if="meta.narrator"><strong>演播：</strong>{{ meta.narrator }}</div>
            <div><strong>方式：</strong>{{ modeLabel(mode) }} · 共 {{ selectedFiles.length }} 集</div>
            <div v-if="transcodeMp3 && selectedNonMp3Count > 0">
              <strong>转码：</strong>将 {{ selectedNonMp3Count }} 个非 MP3 文件转为 MP3（后台异步执行）
            </div>
            <div v-if="mode === 'move'" class="muted">原目录音频将被移走至听书目录。</div>
          </div>
          <div class="btn-row mt-4" style="justify-content:flex-end">
            <button class="btn" :disabled="executing" @click="confirmModal.open = false">取消</button>
            <button
              class="btn"
              :class="confirmModal.isOverwrite ? 'btn-danger' : 'btn-primary'"
              :disabled="executing"
              @click="executeScrape(confirmModal.isOverwrite)"
            >
              {{ executing ? '执行中…' : (confirmModal.isOverwrite ? '确认覆盖重新刮削' : '确认执行') }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, formatBytes, showToast, sourceLabel } from '../api/client'

const route = useRoute()
const router = useRouter()

const browsing = ref(false)
const scanning = ref(false)
const matching = ref(false)
const loadingDetail = ref(false)
const executing = ref(false)

const browseData = ref({ current_rel: '', parent_rel: null, entries: [], shortcuts: [] })
const scanned = ref(null)
const execResult = ref(null)
const activeJob = ref(null)
let jobTimer = null
const confirmModal = reactive({
  open: false,
  isOverwrite: false,
  warningText: '',
})

const matchKeyword = ref('')
const matchCandidates = ref([])
const mode = ref('hardlink')
const embedTags = ref(false)
const transcodeMp3 = ref(false)

const meta = reactive({
  title: '',
  narrator: '',
  author: '',
  pub_year: '',
  intro: '',
  cover_url: '',
  tags: [],
  source: 'local',
  album_id: '',
})

const selectedFiles = computed(() => (scanned.value?.files || []).filter((f) => f.selected))
const selectedNonMp3Count = computed(
  () => selectedFiles.value.filter((f) => String(f.ext || '').toLowerCase() !== '.mp3').length
)

function setMode(m) {
  mode.value = m
  if (m === 'hardlink') {
    transcodeMp3.value = false
    embedTags.value = false
  }
}

function modeLabel(m) {
  return ({ hardlink: '硬链接', move: '移动', copy: '复制', inplace: '原地覆盖整理' })[m] || m
}

function selectedRank(file) {
  let r = 0
  for (const f of scanned.value?.files || []) {
    if (f.selected) r += 1
    if (f.rel_path === file.rel_path) return r
  }
  return '-'
}

async function browse(relPath = '') {
  browsing.value = true
  try {
    const qs = relPath ? `?path=${encodeURIComponent(relPath)}` : ''
    browseData.value = await api.get(`/api/scraper/browse${qs}`)
  } catch (e) {
    showToast(`浏览目录失败：${e.message}`, 'err')
  } finally {
    browsing.value = false
  }
}

async function scanFolder(relPath) {
  scanning.value = true
  execResult.value = null
  try {
    const res = await api.post('/api/scraper/scan', { path: relPath, probe_durations: false })
    scanned.value = res
    mode.value = res.default_mode || 'hardlink'
    embedTags.value = mode.value !== 'hardlink' && !res.has_hardlinks
    transcodeMp3.value = false
    Object.assign(meta, {
      title: res.guessed_title || res.folder_name || '',
      narrator: res.guessed_narrator || '',
      author: res.existing_author || '',
      pub_year: res.existing_year || '',
      intro: res.existing_intro || '',
      cover_url: '',
      tags: [],
      source: res.existing_source || 'local',
      album_id: res.existing_album_id || '',
    })
    matchKeyword.value = meta.title
    matchCandidates.value = []
  } catch (e) {
    showToast(`扫描目录失败：${e.message}`, 'err')
  } finally {
    scanning.value = false
  }
}

function resetSelection() {
  scanned.value = null
  matchCandidates.value = []
}

async function searchMatch() {
  if (!matchKeyword.value.trim()) return
  matching.value = true
  try {
    const res = await api.post('/api/scraper/match', { keyword: matchKeyword.value.trim(), src: 'all' })
    matchCandidates.value = res.candidates || []
    if (!matchCandidates.value.length) showToast('未搜到匹配作品，可缩短关键词再试', 'warn')
  } catch (e) {
    showToast(`匹配搜索失败：${e.message}`, 'err')
  } finally {
    matching.value = false
  }
}

async function applyCandidate(c) {
  loadingDetail.value = true
  try {
    const d = await api.get(`/api/scraper/match-detail/${c.source}/${encodeURIComponent(c.id)}`)
    Object.assign(meta, {
      title: d.title || c.clean_title || c.title || meta.title,
      narrator: d.narrator || c.narrator || meta.narrator,
      author: d.author || meta.author,
      pub_year: d.pub_year || meta.pub_year,
      intro: d.intro || meta.intro,
      cover_url: d.cover_url || c.cover_url || meta.cover_url,
      tags: d.tags || [],
      source: c.source,
      album_id: String(c.id),
    })
    showToast(`已填充《${meta.title}》的元数据`, 'ok')
  } catch (e) {
    // Fallback to search card fields
    Object.assign(meta, {
      title: c.clean_title || c.title || meta.title,
      narrator: c.narrator || meta.narrator,
      cover_url: c.cover_url || meta.cover_url,
      source: c.source,
      album_id: String(c.id),
    })
    showToast(`已选用基础信息（详情拉取失败：${e.message}）`, 'warn')
  } finally {
    loadingDetail.value = false
  }
}

function selectAllFiles(val) {
  for (const f of scanned.value?.files || []) f.selected = val
}

function excludeSkipCandidates() {
  for (const f of scanned.value?.files || []) f.selected = !f.skip_candidate
}

function openConfirmModal(forceOverwrite = false, customWarning = '') {
  if (!scanned.value || !selectedFiles.value.length || !meta.title.trim()) return
  const hasExisting = forceOverwrite || Boolean(scanned.value.has_existing_scrape)
  confirmModal.isOverwrite = hasExisting
  if (customWarning) {
    confirmModal.warningText = customWarning
  } else if (hasExisting) {
    const files = (scanned.value.existing_scrape_files || []).join('、') || '元数据/封面'
    confirmModal.warningText = `检测到本地已有刮削数据（${files}），继续执行将覆盖原有元数据、封面与文件命名，是否确认重新刮削？`
  } else {
    confirmModal.warningText = ''
  }
  confirmModal.open = true
}

function stopJobPoll() {
  if (jobTimer) {
    window.clearInterval(jobTimer)
    jobTimer = null
  }
}

function startJobPoll(jobId) {
  stopJobPoll()
  const pollOnce = async () => {
    try {
      const j = await api.get(`/api/scraper/jobs/${encodeURIComponent(jobId)}`)
      activeJob.value = j
      if (j.status === 'done') {
        stopJobPoll()
        execResult.value = j.result
        const tcTip = j.result?.transcoded_count ? `，转码 MP3 ${j.result.transcoded_count} 集` : ''
        showToast(`整理完成：${j.result?.target_folder}（${j.result?.processed_count} 集${tcTip}）`, 'ok')
        await browse(browseData.value.current_rel)
      } else if (j.status === 'failed') {
        stopJobPoll()
        showToast(`整理失败：${j.error || '未知错误'}`, 'err')
      }
    } catch (e) {
      stopJobPoll()
    }
  }
  pollOnce()
  jobTimer = window.setInterval(pollOnce, 1200)
}

async function executeScrape(overwrite = false) {
  if (!scanned.value || !selectedFiles.value.length) return
  executing.value = true
  try {
    const job = await api.post('/api/scraper/jobs', {
      source_rel: scanned.value.source_rel,
      mode: mode.value,
      title: meta.title.trim(),
      narrator: meta.narrator.trim(),
      author: meta.author.trim(),
      pub_year: meta.pub_year.trim(),
      intro: meta.intro,
      cover_url: meta.cover_url.trim(),
      tags: meta.tags,
      source: meta.source,
      album_id: meta.album_id,
      selected_files: selectedFiles.value.map((f) => ({
        rel_path: f.rel_path,
        title: f.clean_title,
      })),
      embed_tags: (mode.value === 'hardlink' || scanned.value.has_hardlinks) ? false : embedTags.value,
      overwrite: Boolean(overwrite),
      transcode_mp3: mode.value === 'hardlink' ? false : Boolean(transcodeMp3.value),
    })
    confirmModal.open = false
    execResult.value = null
    activeJob.value = job
    scanned.value = null
    if (route.query.path) {
      router.replace({ path: '/scraper' })
    }
    startJobPoll(job.job_id)
  } catch (e) {
    if (!overwrite && e.status === 409) {
      openConfirmModal(true, `${e.message}。继续执行将覆盖原有刮削数据，是否确认重新刮削？`)
    } else {
      confirmModal.open = false
      showToast(`整理失败：${e.message}`, 'err')
    }
  } finally {
    executing.value = false
  }
}

onMounted(async () => {
  await browse('')
  try {
    const jr = await api.get('/api/scraper/jobs')
    const running = (jr.jobs || []).find((j) => j.status === 'running')
    if (running) {
      activeJob.value = running
      startJobPoll(running.job_id)
    }
  } catch {
    // ignore
  }
  const initPath = typeof route.query.path === 'string' ? route.query.path.trim() : ''
  if (initPath) {
    await scanFolder(initPath)
  }
})

onUnmounted(stopJobPoll)
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-panel">
      <div class="modal-header">
        <div style="display:flex;gap:12px;align-items:center;min-width:0">
          <img v-if="effectiveCover" :src="effectiveCover" class="cover-thumb" style="width:52px;height:52px;border-radius:8px" />
          <div style="min-width:0">
            <strong style="font-size:16px;word-break:break-word">{{ detail.title || activeAlbum.title }}</strong>
            <div class="small muted mt-2" style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">
              <span v-if="effectivePlayCount">播放 {{ formatPlayCount(effectivePlayCount, activeAlbum.source) }}</span>
              <span v-if="detail.publish_date || activeAlbum.publish_date">· {{ detail.publish_date || activeAlbum.publish_date }}</span>
              <span v-if="detail.is_finished === true || activeAlbum.is_finished === true" class="badge badge-muted">完结</span>
              <span v-for="tag in (detail.tags || []).slice(0, 3)" :key="tag" class="badge badge-muted">{{ tag }}</span>
            </div>
          </div>
        </div>
        <button class="btn btn-sm" @click="emit('close')">关闭</button>
      </div>

      <div class="modal-body">
        <!-- Highlighted Core Info: Primary Source, Narrator, Episode Count -->
        <div class="hero-meta-strip">
          <div class="hero-meta-cell">
            <div class="hero-meta-label">当前主源</div>
            <div class="hero-meta-val" style="color:var(--brand)">{{ sourceLabel(activeAlbum.source) }}</div>
          </div>
          <div class="hero-meta-cell">
            <div class="hero-meta-label">演播者</div>
            <div class="hero-meta-val" :title="detail.narrator || activeAlbum.narrator || '未知'">
              {{ detail.narrator || activeAlbum.narrator || '未知' }}
            </div>
          </div>
          <div class="hero-meta-cell">
            <div class="hero-meta-label">总集数</div>
            <div class="hero-meta-val">
              {{ effectiveEpisodeCount ? `${effectiveEpisodeCount} 集` : '读取中…' }}
            </div>
          </div>
        </div>

        <!-- 1. Book Synopsis / Intro -->
        <section class="card" style="box-shadow:none">
          <div class="card-title">
            <span>作品简介</span>
            <button
              v-if="effectiveIntro && effectiveIntro.length > 140"
              type="button"
              class="btn btn-sm"
              @click="introExpanded = !introExpanded"
            >
              {{ introExpanded ? '收起' : '展开全文' }}
            </button>
          </div>
          <div v-if="detailLoading && !effectiveIntro" class="small muted">正在加载…</div>
          <div v-else-if="effectiveIntro" class="intro-box" :class="{ 'intro-clamped': !introExpanded && effectiveIntro.length > 140 }">
            {{ effectiveIntro }}
          </div>
          <div v-else class="small muted">暂无作品简介</div>
        </section>

        <!-- 2. Source Switching -->
        <section class="card" style="box-shadow:none" v-if="altSources.length > 1 || altLoading">
          <div class="card-title">
            <span>切换平台源</span>
            <span v-if="altLoading" class="small muted">匹配中…</span>
            <span v-else class="small muted">共 {{ altSources.length }} 个可用平台</span>
          </div>
          <div class="btn-row" style="gap:8px">
            <button
              v-for="cand in altSources"
              :key="candKey(cand)"
              type="button"
              class="btn btn-sm"
              :class="isSameAlbum(cand, activeAlbum) ? 'btn-primary' : ''"
              :title="cand.narrator || cand.title"
              @click="switchPrimarySource(cand)"
            >
              {{ sourceLabel(cand.source) }} · {{ shortNarrator(cand.narrator || cand.id) }}
              <span v-if="cand.episode_count">（{{ cand.episode_count }}集）</span>
            </button>
          </div>
        </section>

        <!-- 3. Basic Speed + Collapsible Advanced Settings -->
        <section class="card" style="box-shadow:none;margin-bottom:0">
          <div class="form-grid" style="align-items:end">
            <div class="field">
              <label>下载速度</label>
              <select v-model="profile" class="select" @change="profileTouched = true">
                <option value="fast">极速模式（QQ/酷我/免费书推荐 · 多路并发）</option>
                <option value="standard">标准模式（均衡）</option>
                <option value="conservative">稳健模式（喜马VIP长篇防风控）</option>
                <option value="custom">自定义参数</option>
              </select>
              <div class="small muted" style="margin-top:4px">{{ speedModeHint }}</div>
            </div>
            <div class="field">
              <label>预计下载</label>
              <input
                :value="episodes.length ? `${effectiveTotal} / ${episodes.length} 集${skipSet.size ? `（跳过 ${skipSet.size}）` : ''}` : (effectiveEpisodeCount ? `${effectiveEpisodeCount} 集` : '读取中…')"
                class="input"
                disabled
                style="background:var(--bg-subtle)"
              />
            </div>
          </div>

          <div class="mt-3" style="border-top:1px solid var(--border);padding-top:10px">
            <button type="button" class="accordion-toggle" @click="showAdvanced = !showAdvanced">
              <span class="small" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <strong>高级设置</strong>
                <span class="muted">书名目录 / 备用源 / 跳集 / 检测</span>
                <span v-if="selectedBackupKeys.size" class="badge badge-info">{{ selectedBackupKeys.size }} 备用源</span>
                <span v-if="skipSet.size" class="badge badge-warn">跳过 {{ skipSet.size }} 集</span>
                <span v-if="probeResult" class="badge" :class="probeDanger ? 'badge-warn' : 'badge-ok'">可用 {{ (probeResult.rate * 100).toFixed(0) }}%</span>
              </span>
              <span class="small muted">{{ showAdvanced ? '收起 ▲' : '展开 ▼' }}</span>
            </button>

            <div v-if="showAdvanced" class="mt-3" style="display:flex;flex-direction:column;gap:12px">
              <div class="form-grid">
                <div class="field">
                  <label>保存书名</label>
                  <input v-model="formTitle" class="input" />
                </div>
                <div class="field">
                  <label>演播者</label>
                  <input v-model="formNarrator" class="input" />
                </div>
              </div>
              <div class="small muted">保存目录：{{ previewFolder }}</div>

              <div v-if="profile === 'custom'" class="form-grid">
                <div class="field">
                  <label>单集间隔（秒）</label>
                  <input v-model.number="custom.sleep_sec" type="number" step="0.5" min="0.5" class="input" />
                </div>
                <div class="field">
                  <label>每批集数</label>
                  <input v-model.number="custom.batch_size" type="number" min="5" class="input" />
                </div>
                <div class="field">
                  <label>批间休息（秒）</label>
                  <input v-model.number="custom.batch_pause_sec" type="number" min="10" class="input" />
                </div>
                <div class="field">
                  <label>单轮上限（集）</label>
                  <input v-model.number="custom.max_per_run" type="number" min="10" class="input" />
                </div>
              </div>

              <!-- Backup Fallback Sources -->
              <div v-if="backupCandidates.length" style="border-top:1px solid var(--border);padding-top:10px">
                <div class="small muted mb-2">单集失败自动切源补下（建议仅勾选同演播版本）：</div>
                <div class="btn-row" style="gap:10px">
                  <label
                    v-for="bk in backupCandidates"
                    :key="'bk-' + candKey(bk)"
                    class="checkbox-row small"
                    :title="bk.narrator || bk.title"
                  >
                    <input
                      type="checkbox"
                      :checked="selectedBackupKeys.has(candKey(bk))"
                      @change="toggleBackup(candKey(bk))"
                    />
                    <span>
                      <span class="badge badge-info" style="margin-right:4px">{{ sourceLabel(bk.source) }}</span>
                      {{ shortNarrator(bk.narrator || bk.title) }}
                      <span v-if="bk.episode_count" class="muted">（{{ bk.episode_count }}集）</span>
                    </span>
                  </label>
                </div>
              </div>

              <!-- Episode Skip Filter -->
              <div style="border-top:1px solid var(--border);padding-top:10px">
                <button type="button" class="accordion-toggle" @click="showEpisodes = !showEpisodes">
                  <span class="small" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                    <strong>剧集跳过筛选</strong>
                    <span v-if="epLoading" class="muted">加载中…</span>
                    <span v-else-if="epError" style="color:var(--err)">{{ epError }}</span>
                    <span v-else-if="hintCount > 0" class="badge badge-warn">{{ hintCount }} 条疑似片花</span>
                    <span v-else class="muted">共 {{ episodes.length }} 集</span>
                  </span>
                  <span class="small muted">{{ showEpisodes ? '收起 ▲' : '展开 ▼' }}</span>
                </button>

                <div v-if="showEpisodes" class="mt-2">
                  <div v-if="epLoading" class="small muted">正在拉取曲目列表…</div>
                  <div v-else-if="epError" class="banner banner-err">{{ epError }}</div>
                  <template v-else>
                    <div class="btn-row mb-2">
                      <button type="button" class="btn btn-sm" :class="epFilter === 'focus' ? 'btn-primary' : ''" @click="epFilter = 'focus'">
                        首尾与疑似片花
                      </button>
                      <button type="button" class="btn btn-sm" :class="epFilter === 'all' ? 'btn-primary' : ''" @click="epFilter = 'all'">
                        全部（{{ episodes.length }}）
                      </button>
                      <button type="button" class="btn btn-sm" :class="epFilter === 'selected' ? 'btn-primary' : ''" @click="epFilter = 'selected'">
                        已跳过（{{ skipSet.size }}）
                      </button>
                      <input v-model="epSearch" class="input" placeholder="筛选集标题…" style="max-width:190px;min-height:30px;font-size:12px" />
                    </div>
                    <div class="table-wrap" style="max-height:220px;overflow-y:auto;border:1px solid var(--border);border-radius:8px">
                      <table class="data-table">
                        <thead>
                          <tr><th style="width:52px">跳过</th><th>集号</th><th>标题</th><th>时长</th><th>提示</th></tr>
                        </thead>
                        <tbody>
                          <tr v-for="ep in visibleEpisodes" :key="ep.index">
                            <td>
                              <input type="checkbox" :checked="skipSet.has(ep.index)" @change="toggleSkip(ep.index)" />
                            </td>
                            <td>#{{ ep.index }}</td>
                            <td style="word-break:break-word">{{ ep.title }}</td>
                            <td class="small">{{ formatDuration(ep.duration_sec) }}</td>
                            <td>
                              <span v-if="ep.skip_candidate" class="badge badge-warn">{{ ep.skip_reason_hint }}</span>
                              <span v-else-if="ep.is_edge" class="badge badge-muted">首尾</span>
                              <span v-if="ep.is_paid" class="badge badge-info" style="margin-left:4px">付费</span>
                            </td>
                          </tr>
                          <tr v-if="!visibleEpisodes.length">
                            <td colspan="5" class="muted" style="text-align:center">当前筛选下无曲目</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  </template>
                </div>
              </div>

              <!-- Optional Probe / Sample Check -->
              <div style="border-top:1px solid var(--border);padding-top:10px">
                <div class="btn-row mb-2">
                  <button type="button" class="btn btn-sm" :disabled="probing" @click="runProbe">
                    {{ probing ? '检测中…' : (probeResult ? '重测链接可用率' : '检查链接可用率') }}
                  </button>
                  <button type="button" class="btn btn-sm" :disabled="trialRunning" @click="runTrial">
                    {{ trialRunning ? '抽检中…' : (trialTask ? '重抽 3 集时长' : '抽检 3 集音频时长') }}
                  </button>
                </div>

                <div v-if="probeResult" class="banner" :class="probeDanger ? 'banner-err' : (probeResult.rate >= 0.9 ? 'banner-ok' : 'banner-warn')">
                  <strong>抽样可用 {{ probeResult.ok_count }}/{{ probeResult.sample_count }}（{{ (probeResult.rate * 100).toFixed(0) }}%）</strong>
                  — {{ probeResult.verdict }}
                </div>

                <div v-if="trialError" class="banner banner-err">{{ trialError }}</div>

                <div v-if="trialTask">
                  <div class="banner" :class="trialPassed ? 'banner-ok' : 'banner-warn'">
                    <template v-if="trialPassed">
                      <strong>抽检通过</strong>（平均每集 {{ formatDuration(trialResult.avg_duration_sec) }}）
                    </template>
                    <template v-else>
                      <strong>抽检提示：{{ trialResult.blocked_reason || trialTask.last_error }}</strong>
                    </template>
                  </div>
                  <div class="table-wrap" v-if="trialResult.episodes?.length">
                    <table class="data-table">
                      <thead>
                        <tr><th>集号</th><th>标题</th><th>时长</th><th>体积</th><th>结果</th></tr>
                      </thead>
                      <tbody>
                        <tr v-for="ep in trialResult.episodes" :key="ep.index">
                          <td>#{{ ep.index }}</td>
                          <td>{{ ep.title }}</td>
                          <td :style="ep.short_warn ? 'color:var(--err);font-weight:700' : ''">
                            {{ formatDuration(ep.duration) }}
                          </td>
                          <td>{{ formatBytes(ep.size) }}</td>
                          <td>
                            <span v-if="ep.done && !ep.short_warn" class="badge badge-ok">正常</span>
                            <span v-else-if="ep.done && ep.short_warn" class="badge badge-err">时长较短</span>
                            <span v-else class="badge badge-err">{{ ep.error || '失败' }}</span>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>

      <div class="modal-footer" style="flex-wrap:wrap;gap:8px">
        <button type="button" class="btn" style="margin-right:auto" @click="searchOtherSources">搜索全部版本</button>
        <label class="checkbox-row small" style="margin-right:4px">
          <input type="checkbox" v-model="autoSubscribe" />
          下载并开启追更
        </label>
        <button type="button" class="btn" @click="emit('close')">取消</button>
        <button type="button" class="btn btn-primary" :disabled="submitting" @click="submitDownload">
          {{ submitting ? '正在加入下载队列…' : (autoSubscribe ? '下载并追更' : '开始下载') }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, formatBytes, formatDuration, formatPlayCount, showToast, sourceLabel } from '../api/client'

const props = defineProps({
  album: { type: Object, required: true },
  defaultAutoSubscribe: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'search-title'])
const router = useRouter()

const activeAlbum = ref({ ...props.album })
const autoSubscribe = ref(Boolean(props.defaultAutoSubscribe))
const detailLoading = ref(false)
const detail = reactive({
  title: '',
  narrator: '',
  cover_url: '',
  intro: '',
  publish_date: '',
  episode_count: null,
  play_count: null,
  is_finished: null,
  tags: [],
})
const introExpanded = ref(false)

const altLoading = ref(false)
const altSources = ref([{ ...props.album }])
const selectedBackupKeys = reactive(new Set())

const showAdvanced = ref(false)
const showEpisodes = ref(false)

const probing = ref(false)
const probeResult = ref(null)

const trialRunning = ref(false)
const trialTask = ref(null)
const trialError = ref('')

const epLoading = ref(false)
const epError = ref('')
const episodes = ref([])
const epFilter = ref('focus')
const epSearch = ref('')
const skipSet = reactive(new Set())

const formTitle = ref(cleanCoreTitle(props.album.title || ''))
const formNarrator = ref(props.album.narrator || '')
const autoCleanNames = ref(true)
const profileTouched = ref(false)
const settingsDefaultProfile = ref('conservative')
const profile = ref(props.album.source === 'qqvip' || props.album.source === 'kw' ? 'fast' : 'conservative')
const isAllFreeXima = computed(
  () => activeAlbum.value.source === 'xima' && episodes.value.length > 0 && episodes.value.every((e) => !e.is_paid)
)
const speedModeHint = computed(() => {
  if (profile.value === 'fast') {
    if (isAllFreeXima.value) return '全免费专辑将批量匿名取链 + 3路并发下载，不易触发风控'
    if (activeAlbum.value.source === 'xima') return 'VIP专辑使用极速可能提高风控冷却概率，可随时降档'
    return '3~4路并发下载，大幅缩短整本耗时'
  }
  if (profile.value === 'standard') return activeAlbum.value.source === 'qqvip' ? '3路并发，兼顾稳定与速度' : '适中间隔顺序下载'
  if (profile.value === 'conservative') return '低频顺序下载，适合喜马VIP长篇防风控'
  return '可在高级设置自定义间隔与单轮集数'
})
const folderTemplate = ref('{title} - {narrator}')
const custom = reactive({
  sleep_sec: props.album.source === 'xima' ? 8 : (props.album.source === 'qqvip' ? 4 : 1),
  batch_size: 30,
  batch_pause_sec: props.album.source === 'xima' ? 150 : (props.album.source === 'qqvip' ? 120 : 45),
  max_per_run: props.album.source === 'xima' ? 100 : 200,
})
const submitting = ref(false)

function candKey(item) {
  return `${item.source}:${item.id}`
}

function isSameAlbum(a, b) {
  return a.source === b.source && String(a.id) === String(b.id)
}

function shortNarrator(val) {
  const s = String(val || '').trim()
  if (!s) return '未知演播'
  if (s.includes('&')) {
    const parts = s.split('&').map((p) => p.trim()).filter(Boolean)
    if (parts.length > 2) return `${parts[0]}&${parts[1]}等`
  }
  return s.length > 16 ? `${s.slice(0, 16)}…` : s
}

const backupCandidates = computed(() =>
  altSources.value.filter((c) => !isSameAlbum(c, activeAlbum.value))
)

function toggleBackup(k) {
  if (selectedBackupKeys.has(k)) selectedBackupKeys.delete(k)
  else selectedBackupKeys.add(k)
}

const effectiveCover = computed(() => detail.cover_url || activeAlbum.value.cover_url || '')
const effectiveIntro = computed(() => (detail.intro || activeAlbum.value.intro || '').trim())
const effectiveEpisodeCount = computed(() => episodes.value.length || detail.episode_count || activeAlbum.value.episode_count || null)
const effectivePlayCount = computed(() => detail.play_count ?? activeAlbum.value.play_count ?? null)
const hintCount = computed(() => episodes.value.filter((e) => e.skip_candidate).length)

const trialResult = computed(() => trialTask.value?.trial_result || {})
const trialPassed = computed(() => trialTask.value?.status === 'done' && Boolean(trialResult.value.passed))
const probeDanger = computed(() =>
  Boolean(probeResult.value && (probeResult.value.ximalaya_exclusive_suspected || probeResult.value.suspected_preview || probeResult.value.rate < 0.5))
)
const effectiveTotal = computed(() => Math.max(0, episodes.value.length - skipSet.size))

function cleanCoreTitle(t) {
  const head = String(t || '').split(/[丨|｜【\[]/)[0].trim()
  if (head.startsWith('《') && head.endsWith('》') && head.length > 2) {
    return head.slice(1, -1).trim()
  }
  return head || String(t || '').trim()
}

const previewFolder = computed(() => {
  const rawT = (formTitle.value || activeAlbum.value.id).trim()
  const t = autoCleanNames.value ? cleanCoreTitle(rawT) : rawT
  const n = (formNarrator.value || '').trim()
  if (!n && folderTemplate.value.includes('{narrator}')) {
    return `${t}[${activeAlbum.value.source}-${activeAlbum.value.id}]`
  }
  const name = folderTemplate.value
    .replace('{title}', t)
    .replace('{narrator}', n)
    .replace('{source}', activeAlbum.value.source)
    .replace('{album_id}', String(activeAlbum.value.id))
    .replace(/^\s*[-_]+\s*|\s*[-_]+\s*$/g, '')
    .trim()
  return name || t
})

const visibleEpisodes = computed(() => {
  let list = episodes.value
  const kw = epSearch.value.trim().toLowerCase()
  if (epFilter.value === 'focus') {
    list = list.filter((e) => e.is_edge || e.skip_candidate || skipSet.has(e.index))
  } else if (epFilter.value === 'selected') {
    list = list.filter((e) => skipSet.has(e.index))
  }
  if (kw) {
    list = list.filter((e) => (e.title || '').toLowerCase().includes(kw) || String(e.index).includes(kw))
  }
  return list
})

function toggleSkip(idx) {
  if (skipSet.has(idx)) skipSet.delete(idx)
  else skipSet.add(idx)
}

function searchOtherSources() {
  const kw = (formTitle.value || activeAlbum.value.title || '').split(/[丨|｜]/)[0].trim()
  emit('search-title', kw || activeAlbum.value.title)
  emit('close')
}

function switchPrimarySource(cand) {
  if (isSameAlbum(cand, activeAlbum.value)) return
  activeAlbum.value = { ...cand }
  formTitle.value = autoCleanNames.value ? cleanCoreTitle(cand.title || formTitle.value) : (cand.title || formTitle.value)
  formNarrator.value = cand.narrator || ''
  probeResult.value = null
  trialTask.value = null
  trialError.value = ''
  profileTouched.value = false
  profile.value = (cand.source === 'qqvip' || cand.source === 'kw') ? 'fast' : settingsDefaultProfile.value
  skipSet.clear()
  selectedBackupKeys.clear()
  loadDetail()
  loadEpisodes()
}

function cleanTitleCore(t) {
  return String(t || '')
    .split(/[丨|｜(\[【]/)[0]
    .replace(/[\s·•\-_:：]+/g, '')
    .toLowerCase()
}

function narratorOverlap(a, b) {
  const na = String(a || '').replace(/讲故事|演播|有声剧|工作室|广播剧/g, '').trim().toLowerCase()
  const nb = String(b || '').replace(/讲故事|演播|有声剧|工作室|广播剧/g, '').trim().toLowerCase()
  if (!na || !nb) return false
  return na.includes(nb) || nb.includes(na)
}

async function loadAlternatives() {
  const rawTitle = String(props.album.title || '').split(/[丨|｜(\[【]/)[0].trim()
  if (!rawTitle) return
  altLoading.value = true
  try {
    const res = await api.get(`/api/search?src=all&q=${encodeURIComponent(rawTitle)}`)
    const list = res.results || []
    const baseCore = cleanTitleCore(props.album.title)
    const baseEp = Number(props.album.episode_count || 0)
    const baseNarr = String(props.album.narrator || '')

    // Score candidates and pick ONLY the single best match per other platform
    const bestBySource = new Map()
    for (const item of list) {
      if (item.source === props.album.source) continue
      const itemCore = cleanTitleCore(item.title)
      if (!itemCore) continue
      const exactTitle = itemCore === baseCore
      const fuzzyTitle = !exactTitle && (itemCore.includes(baseCore) || baseCore.includes(itemCore))
      if (!exactTitle && !fuzzyTitle) continue

      const ep = item.episode_count != null ? Number(item.episode_count) : null
      // Filter out OSTs / single-song albums / tiny clips when base is a full audiobook
      if (baseEp >= 50 && ep !== null && ep < Math.max(15, Math.floor(baseEp * 0.2))) {
        continue
      }
      if (baseEp >= 10 && ep !== null && ep <= 3) {
        continue
      }

      let score = exactTitle ? 50 : 20
      if (narratorOverlap(baseNarr, item.narrator)) score += 100
      if (ep !== null && baseEp > 0) {
        const ratio = Math.min(ep, baseEp) / Math.max(ep, baseEp)
        score += ratio * 60
      } else if (ep === null) {
        // Kuwo search omits episode_count: prefer audiobook/multi-cast/narrator tags over single songs
        const metaTxt = `${item.title || ''} ${item.narrator || ''}`
        score += /(说书|演播|有声|多播|多人|剧社|工作室|评书|完结)/.test(metaTxt) ? 30 : 5
      }

      const prev = bestBySource.get(item.source)
      if (!prev || score > prev.score) {
        bestBySource.set(item.source, { item, score })
      }
    }

    const picked = [{ ...props.album }]
    for (const entry of bestBySource.values()) {
      picked.push(entry.item)
    }
    altSources.value = picked
    selectedBackupKeys.clear()
  } catch {
    // non-fatal
  } finally {
    altLoading.value = false
  }
}

async function loadDetail() {
  detailLoading.value = true
  Object.assign(detail, {
    title: '',
    narrator: '',
    cover_url: '',
    intro: '',
    publish_date: '',
    episode_count: null,
    play_count: null,
    is_finished: null,
    tags: [],
  })
  try {
    const src = activeAlbum.value.source
    const id = activeAlbum.value.id
    const res = await api.get(`/api/albums/${src}/${encodeURIComponent(id)}/detail`)
    Object.assign(detail, res || {})
    if (!formTitle.value && res.title) formTitle.value = res.title
    if (!formNarrator.value && res.narrator) formNarrator.value = res.narrator
  } catch {
    // keep fallback metadata
  } finally {
    detailLoading.value = false
  }
}

async function loadEpisodes() {
  epLoading.value = true
  epError.value = ''
  try {
    const src = activeAlbum.value.source
    const id = activeAlbum.value.id
    const res = await api.get(`/api/albums/${src}/${encodeURIComponent(id)}/episodes`)
    episodes.value = res.episodes || []
    if (!formTitle.value && res.title) formTitle.value = res.title
    if (!profileTouched.value) {
      if (src === 'qqvip' || src === 'kw' || (src === 'xima' && episodes.value.length > 0 && episodes.value.every((e) => !e.is_paid))) {
        profile.value = 'fast'
      }
    }
  } catch (e) {
    epError.value = e.message || '拉取曲目失败'
  } finally {
    epLoading.value = false
  }
}

async function runProbe() {
  probing.value = true
  try {
    const src = activeAlbum.value.source
    const id = activeAlbum.value.id
    probeResult.value = await api.post(
      `/api/albums/${src}/${encodeURIComponent(id)}/probe`,
      { sample_n: src === 'qqvip' ? 20 : (src === 'kw' ? 10 : 3) }
    )
    showToast('资源可用率检查完成', probeResult.value.rate >= 0.9 ? 'ok' : 'warn')
  } catch (e) {
    showToast(`检查失败：${e.message}`, 'err')
  } finally {
    probing.value = false
  }
}

async function runTrial() {
  trialRunning.value = true
  trialError.value = ''
  try {
    const res = await api.post('/api/tasks', {
      task_type: 'trial',
      source: activeAlbum.value.source,
      album_id: String(activeAlbum.value.id),
      title: formTitle.value || activeAlbum.value.title,
      narrator: formNarrator.value || activeAlbum.value.narrator,
      sample_count: 3,
    })
    trialTask.value = res
    showToast(res.status === 'done' ? '抽检正常' : '抽检存在异常，请查看详情', res.status === 'done' ? 'ok' : 'warn')
  } catch (e) {
    trialError.value = e.message || '抽检失败'
  } finally {
    trialRunning.value = false
  }
}

async function submitDownload() {
  if (submitting.value) return
  submitting.value = true
  try {
    const fallbacks = backupCandidates.value
      .filter((b) => selectedBackupKeys.has(candKey(b)))
      .map((b) => ({ source: b.source, album_id: String(b.id), title: b.title || '' }))

    const body = {
      task_type: 'download',
      source: activeAlbum.value.source,
      album_id: String(activeAlbum.value.id),
      title: formTitle.value || activeAlbum.value.title,
      narrator: formNarrator.value || activeAlbum.value.narrator,
      profile: profile.value,
      skip: Array.from(skipSet).sort((a, b) => a - b),
      trial_task_id: trialPassed.value ? trialTask.value.id : null,
      estimated_total: effectiveTotal.value || episodes.value.length || detail.episode_count || activeAlbum.value.episode_count || 0,
      custom_params: profile.value === 'custom' ? { ...custom } : null,
      fallback_sources: fallbacks,
      auto_subscribe: Boolean(autoSubscribe.value),
    }
    const task = await api.post('/api/tasks', body)
    window.dispatchEvent(new Event('audiohub:tasks-changed'))
    showToast(autoSubscribe.value ? '已加入下载队列并开启追更' : '已开始下载', 'ok')
    emit('close')
    router.push(`/tasks/${task.id}`)
  } catch (e) {
    showToast(`创建任务失败：${e.message}`, 'err')
  } finally {
    submitting.value = false
  }
}

async function loadDefaults() {
  try {
    const res = await api.get('/api/settings')
    if (res?.settings) {
      const s = res.settings
      autoCleanNames.value = s.auto_clean_names !== false
      if (!autoCleanNames.value && props.album.title) {
        formTitle.value = props.album.title
      }
      if (s.default_risk_profile === 'conservative' || s.default_risk_profile === 'standard' || s.default_risk_profile === 'fast') {
        settingsDefaultProfile.value = s.default_risk_profile
        if (!profileTouched.value && activeAlbum.value.source !== 'qqvip' && activeAlbum.value.source !== 'kw' && !isAllFreeXima.value) {
          profile.value = s.default_risk_profile
        }
      }
      if (s.folder_template) folderTemplate.value = s.folder_template
    }
  } catch {
    // non-fatal defaults
  }
}

onMounted(() => {
  loadDetail()
  loadEpisodes()
  loadAlternatives()
  loadDefaults()
})
</script>

<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">书库追更</h1>
        <p class="page-subtitle">管理听书库连载追更，或从热门连载挑书利用每日闲置下载配额</p>
      </div>
      <div class="btn-row">
        <button v-if="activeTab === 'library'" class="btn" :disabled="auditing || !filteredBooks.length"
                title="只读检查清单和文件。无清单时按目录核对编号，不会启动下载" @click="auditBooks(filteredBooks)">
          {{ auditing ? auditProgress : '体检当前列表' }}
        </button>
        <button v-if="activeTab === 'library'" class="btn" :disabled="importing" @click="importLibrary">
          {{ importing ? '扫描导入中…' : '扫描导入存量库' }}
        </button>
        <button v-if="activeTab === 'library'" class="btn btn-primary" :disabled="checkingAll" @click="checkAll">
          {{ checkingAll ? '检查中…' : '立即检查全部订阅' }}
        </button>
      </div>
    </div>

    <div class="tab-pills mb-3">
      <button
        type="button"
        class="tab-pill"
        :class="{ active: activeTab === 'library' }"
        @click="activeTab = 'library'"
      >
        我的书库（{{ books.length }}）
      </button>
      <button
        type="button"
        class="tab-pill"
        :class="{ active: activeTab === 'hot' }"
        @click="switchToHot"
      >
        热门连载
      </button>
    </div>

    <template v-if="activeTab === 'library'">
    <div class="banner banner-info" v-if="libraryRoot">
      听书目录：<code>{{ libraryRoot }}</code> · 已登记 <strong>{{ books.length }}</strong> 本 · 已订阅追更
      <strong>{{ subscribedCount }}</strong> 本 · 每日自动检查时间 <strong>{{ checkHour }}:15</strong>
    </div>

    <div class="card">
      <div class="card-title">
        <div class="btn-row">
          <button class="btn btn-sm" :class="filter === 'all' ? 'btn-primary' : ''" @click="filter = 'all'">
            全部（{{ books.length }}）
          </button>
          <button class="btn btn-sm" :class="filter === 'subscribed' ? 'btn-primary' : ''" @click="filter = 'subscribed'">
            已订阅（{{ subscribedCount }}）
          </button>
          <button class="btn btn-sm" :class="filter === 'online' ? 'btn-primary' : ''" @click="filter = 'online'">
            可续更来源（{{ onlineCount }}）
          </button>
        </div>
        <button class="btn btn-sm" @click="load">刷新</button>
      </div>

      <div v-if="!filteredBooks.length" class="empty-state">
        暂无已登记书目，点击右上角「扫描导入存量库」即可只读导入正式听书库（不改动任何磁盘文件）
      </div>

      <div v-else class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>书名 / 目录</th>
              <th>演播</th>
              <th>来源</th>
              <th>集数</th>
              <th>连载订阅</th>
              <th>最近检查</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="b in filteredBooks" :key="b.id">
              <td style="min-width:180px">
                <strong>{{ b.title }}</strong>
                <div v-if="audits[b.id]" class="audit small">
                  <span v-if="audits[b.id].status === 'unverified'" class="muted">{{ audits[b.id].reason }}</span>
                  <template v-else>
                    <span class="badge" :class="auditClass(audits[b.id])">{{ auditLabel(audits[b.id]) }}</span>
                    <button class="btn btn-sm" @click="preview = { book: b, report: audits[b.id] }">
                      {{ audits[b.id].issues?.length || audits[b.id].matches?.length ? '修复预览' : '查看范围' }}
                    </button>
                  </template>
                </div>
                <div class="small muted" style="word-break:break-all">{{ shortDir(b.library_dir) }}</div>
              </td>
              <td class="small">{{ b.narrator || '-' }}</td>
              <td>
                <span class="badge" :class="isOnline(b) ? 'badge-info' : 'badge-muted'">
                  {{ isOnline(b) ? sourceLabel(b.source) : '本地' }}
                </span>
                <div v-if="b.album_id" class="small muted"><code>{{ b.album_id }}</code></div>
              </td>
              <td class="small">
                <strong>{{ b.last_ep_count || 0 }}</strong> 集
                <span v-if="b.last_new_count > 0" class="badge badge-ok" style="margin-left:4px">+{{ b.last_new_count }}</span>
              </td>
              <td>
                <button
                  v-if="isOnline(b)"
                  type="button"
                  role="switch"
                  :aria-checked="b.is_subscribed"
                  :aria-label="b.is_subscribed ? '关闭追更' : '开启追更'"
                  class="toggle-switch"
                  :class="{ on: b.is_subscribed }"
                  :disabled="busyId === b.id"
                  @click="toggleSub(b, !b.is_subscribed)"
                >
                  <span class="toggle-knob" />
                </button>
                <span v-else class="small muted">未绑定源</span>
              </td>
              <td class="small">
                <div v-if="b.last_checked_at">{{ b.last_checked_at }}</div>
                <div v-else class="muted">未检查</div>
                <div v-if="b.last_check_error" style="color:var(--err);max-width:200px;word-break:break-word">
                  {{ b.last_check_error }}
                </div>
              </td>
              <td style="white-space:nowrap">
                <div class="btn-row" style="flex-wrap:nowrap;gap:6px">
                  <button class="btn btn-sm" :disabled="auditing" @click="auditBooks([b])">体检</button>
                  <button class="btn btn-sm" @click="scanning = b">音频检测</button>
                  <button
                    v-if="isOnline(b)"
                    class="btn btn-sm"
                    :disabled="busyId === b.id"
                    @click="checkOne(b)"
                  >检查更新</button>
                  <button
                    v-if="absEnabled"
                    class="btn btn-sm"
                    :disabled="busyId === b.id"
                    title="按 ABS 音轨安全追加新章节（自动备份旧章节，不触发重扫）"
                    @click="syncAbs(b)"
                  >ABS 补章</button>
                  <button
                    class="btn btn-sm btn-danger-outline"
                    :disabled="busyId === b.id"
                    title="仅移除数据库登记，绝不删除磁盘音频文件"
                    @click="removeRecord(b)"
                  >移除记录</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    </template>

    <!-- Hot Serials Discovery Tab -->
    <template v-else>
      <div v-if="qqQuota" class="card mb-3" style="padding:12px 16px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px">
          <div class="small">
            <strong>QQ 音乐今日剩余配额：{{ qqRemaining }} / {{ qqQuota.daily_limit }} 集</strong>
            <span class="muted" style="margin-left:8px">（今日已下 {{ qqQuota.download_count }} 集）</span>
          </div>
          <span class="small muted">挑几本热门连载，充分利用每日闲置额度</span>
        </div>
        <div class="progress-track">
          <div
            class="progress-fill ok"
            :style="{ width: Math.min(100, (qqQuota.download_count / Math.max(1, qqQuota.daily_limit)) * 100) + '%' }"
          />
        </div>
      </div>

      <div class="card">
        <div class="card-title" style="flex-wrap:wrap;gap:10px">
          <div class="tab-pills">
            <button
              type="button"
              class="tab-pill"
              :class="{ active: hotSource === 'qqvip' }"
              @click="switchHotSource('qqvip')"
            >
              QQ音乐热门小说
            </button>
            <button
              type="button"
              class="tab-pill"
              :class="{ active: hotSource === 'xima' }"
              @click="switchHotSource('xima')"
            >
              喜马拉雅热门
            </button>
          </div>
          <div class="btn-row" style="gap:12px;flex-wrap:wrap">
            <label class="checkbox-row small">
              <input type="checkbox" v-model="onlySerial" />
              仅看连载中
            </label>
            <label class="checkbox-row small">
              <input type="checkbox" v-model="hideOwned" />
              隐藏已在库/下载中
            </label>
            <button type="button" class="btn btn-sm" :disabled="hotLoading" @click="loadHot">
              {{ hotLoading ? '加载中…' : '刷新' }}
            </button>
          </div>
        </div>

        <div class="tab-pills mb-3" v-if="hotSource === 'xima' && hotCategories.length">
          <button
            v-for="c in hotCategories"
            :key="c.code"
            type="button"
            class="tab-pill"
            :class="{ active: hotCategory === c.code }"
            @click="switchHotCat(c.code)"
          >
            {{ c.name }}
          </button>
        </div>

        <div v-if="hotError" class="banner banner-warn">{{ hotError }}</div>
        <div v-else-if="hotLoading && !hotItems.length" class="empty-state">正在加载热门连载…</div>
        <div v-else-if="!displayedHotItems.length" class="empty-state">
          当前筛选下暂无未囤书目，可取消勾选筛选或翻到下一页
        </div>
        <div v-else>
          <div class="discover-grid">
            <div
              v-for="it in displayedHotItems"
              :key="`${it.source}:${it.id}`"
              class="discover-card clickable-book"
              @click="selectedAlbum = it"
            >
              <img v-if="it.cover_url" :src="it.cover_url" class="discover-cover" loading="lazy" />
              <div style="min-width:0;flex:1;display:flex;flex-direction:column;justify-content:space-between;gap:6px">
                <div>
                  <div class="book-title-link" style="font-weight:600;line-height:1.35;word-break:break-word">
                    <span v-if="it.rank" class="badge badge-brand" style="margin-right:4px">#{{ it.rank }}</span>{{ it.title }}
                  </div>
                  <div class="small muted mt-2">
                    演播：{{ it.narrator || '未知' }}<span v-if="it.episode_count"> · {{ it.episode_count }} 集</span>
                  </div>
                  <div class="small muted" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:4px">
                    <span v-if="it.play_count">播放 {{ formatPlayCount(it.play_count, it.source) }}</span>
                    <span v-if="it.is_finished" class="badge badge-muted">完结</span>
                    <span v-else-if="it.source === 'xima'" class="badge badge-ok">连载中</span>
                    <span v-if="it.local_label || it.in_library" class="badge badge-info">{{ it.local_label || '已在库' }}</span>
                  </div>
                </div>
                <div class="btn-row" @click.stop>
                  <button
                    class="btn btn-sm btn-primary"
                    :disabled="subBusyKey === `${it.source}:${it.id}` || it.local_status === 'downloading'"
                    @click="quickDownloadAndSubscribe(it)"
                  >
                    {{
                      subBusyKey === `${it.source}:${it.id}`
                        ? '提交中…'
                        : (it.local_status === 'downloading' ? '下载中' : '下载并追更')
                    }}
                  </button>
                  <button class="btn btn-sm" @click="selectedAlbum = it">查看</button>
                </div>
              </div>
            </div>
          </div>
          <div v-if="hotTotal > 24" class="btn-row mt-3" style="justify-content:center">
            <button type="button" class="btn btn-sm" :disabled="hotPage <= 1 || hotLoading" @click="changeHotPage(-1)">上一页</button>
            <span class="small muted">第 {{ hotPage }} 页（共 {{ hotTotal }} 本）</span>
            <button type="button" class="btn btn-sm" :disabled="hotPage * 24 >= hotTotal || hotLoading" @click="changeHotPage(1)">下一页</button>
          </div>
        </div>
      </div>
    </template>

    <AudioCheck v-if="scanning" :book="scanning" @close="scanning = null" />
    <BookAuditPreview v-if="preview" :book="preview.book" :report="preview.report" @close="preview = null" />
    <AlbumWorkflowModal
      v-if="selectedAlbum"
      :album="selectedAlbum"
      :default-auto-subscribe="true"
      @close="selectedAlbum = null"
      @search-title="goSearchTitle"
    />
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, formatPlayCount, showToast, sourceLabel } from '../api/client'
import AudioCheck from '../components/AudioCheck.vue'
import BookAuditPreview from '../components/BookAuditPreview.vue'
import AlbumWorkflowModal from '../components/AlbumWorkflowModal.vue'

const router = useRouter()

const activeTab = ref('library')
const books = ref([])
const libraryRoot = ref('')
const absEnabled = ref(false)
const checkHour = ref(10)
const filter = ref('all')
const importing = ref(false)
const checkingAll = ref(false)
const busyId = ref('')

const scanning = ref(null)
const preview = ref(null)
const audits = ref({})

function auditClass(report) {
  if (report.status === 'review') return 'badge-warn'
  return report.mode === 'filenames' ? 'badge-info' : 'badge-ok'
}

function auditLabel(report) {
  const summary = report.mode === 'filenames' ? `按文件名检查 ${report.checked} 个文件` : `已核对 ${report.checked} 集`
  if (report.issues?.length) return summary + ` · ${report.issues.length} 项待核对`
  if (report.matches?.length) return summary + ` · ${report.matches.length} 个名称差异`
  return summary
}

const auditing = ref(false)
const auditProgress = ref('')

async function auditBooks(selected) {
  if (auditing.value) return
  const queue = [...selected]
  auditing.value = true
  let filenames = 0
  let review = 0
  let unavailable = 0
  try {
    for (const [index, book] of queue.entries()) {
      auditProgress.value = `体检中 ${index + 1}/${queue.length}`
      try {
        const result = await api.get(`/api/books/${book.id}/audit`)
        audits.value[book.id] = result
        if (result.mode === 'filenames' && result.checked) filenames++
        if (result.status === 'review') review++
        if (result.status === 'unverified') unavailable++
      } catch (err) {
        if (err.status === 401) return
        audits.value[book.id] = { status: 'unverified', reason: err.message }
        unavailable++
      }
    }
    showToast(`已体检 ${queue.length} 本（按文件名 ${filenames} 本），${review} 本待核对，${unavailable} 本无法核对`,
      review || unavailable ? 'warn' : 'ok')
  } finally {
    auditing.value = false
  }
}

// Hot serials state
const qqQuota = ref(null)
const hotSource = ref('qqvip')
const hotCategory = ref('')
const hotCategories = ref([])
const hotItems = ref([])
const hotPage = ref(1)
const hotTotal = ref(0)
const hotLoading = ref(false)
const hotError = ref('')
const hotLoadedOnce = ref(false)
const onlySerial = ref(true)
const hideOwned = ref(true)
const subBusyKey = ref('')
const selectedAlbum = ref(null)

const qqRemaining = computed(() => {
  if (!qqQuota.value) return 0
  return Math.max(0, Number(qqQuota.value.daily_limit || 0) - Number(qqQuota.value.download_count || 0))
})

const displayedHotItems = computed(() => {
  return (hotItems.value || []).filter((it) => {
    if (onlySerial.value && it.is_finished) return false
    if (hideOwned.value && (it.in_library || it.local_status === 'downloading')) return false
    return true
  })
})

function isOnline(b) {
  return ['xima', 'qqvip', 'kw'].includes(b.source) && Boolean(b.album_id)
}

function shortDir(p) {
  if (!p) return ''
  const parts = String(p).split('/')
  return parts[parts.length - 1] || p
}

const subscribedCount = computed(() => books.value.filter((b) => b.is_subscribed).length)
const onlineCount = computed(() => books.value.filter((b) => isOnline(b)).length)
const filteredBooks = computed(() => {
  if (filter.value === 'subscribed') return books.value.filter((b) => b.is_subscribed)
  if (filter.value === 'online') return books.value.filter((b) => isOnline(b))
  return books.value
})

async function load() {
  try {
    const [bRes, sRes, srcRes] = await Promise.all([
      api.get('/api/books'),
      api.get('/api/subscriptions'),
      api.get('/api/sources'),
    ])
    audits.value = {}
    books.value = bRes.books || []
    libraryRoot.value = bRes.library_root || ''
    absEnabled.value = Boolean(bRes.abs_enabled)
    checkHour.value = sRes.check_hour || 10
    const qqSrc = (srcRes.sources || []).find((s) => s.name === 'qqvip')
    qqQuota.value = qqSrc?.quota || null
  } catch (e) {
    showToast(`加载书库失败：${e.message}`, 'err')
  }
}

async function loadHot() {
  hotLoading.value = true
  hotError.value = ''
  try {
    const tab = hotSource.value === 'qqvip' ? 'novel' : 'hot'
    const res = await api.get(
      `/api/discover?source=${hotSource.value}&tab=${tab}&subcategory=${encodeURIComponent(hotCategory.value)}&page=${hotPage.value}`
    )
    hotItems.value = res.items || []
    hotTotal.value = Number(res.total || 0)
    if (res.categories?.length) hotCategories.value = res.categories
    hotLoadedOnce.value = true
  } catch (e) {
    hotError.value = e.message || '加载热门连载失败'
  } finally {
    hotLoading.value = false
  }
}

function switchToHot() {
  activeTab.value = 'hot'
  if (!hotLoadedOnce.value) loadHot()
}

function switchHotSource(s) {
  if (hotSource.value === s) return
  hotSource.value = s
  hotCategory.value = ''
  hotPage.value = 1
  loadHot()
}

function switchHotCat(code) {
  hotCategory.value = code
  hotPage.value = 1
  loadHot()
}

function changeHotPage(delta) {
  hotPage.value = Math.max(1, hotPage.value + delta)
  loadHot()
}

async function quickDownloadAndSubscribe(it) {
  const key = `${it.source}:${it.id}`
  subBusyKey.value = key
  try {
    await api.post('/api/tasks', {
      task_type: 'download',
      source: it.source,
      album_id: String(it.id),
      title: it.title || String(it.id),
      narrator: it.narrator || '',
      profile: it.source === 'qqvip' ? 'fast' : 'conservative',
      estimated_total: Number(it.episode_count || 0),
      auto_subscribe: true,
    })
    it.local_status = 'downloading'
    it.local_label = '下载中'
    window.dispatchEvent(new Event('audiohub:tasks-changed'))
    showToast(`《${it.title}》已加入下载队列并开启追更`, 'ok')
    await load()
  } catch (e) {
    showToast(`创建下载任务失败：${e.message}`, 'err')
  } finally {
    subBusyKey.value = ''
  }
}

function goSearchTitle(title) {
  router.push({ path: '/search', query: { q: title } })
}

async function importLibrary() {
  importing.value = true
  try {
    const res = await api.post('/api/books/import')
    showToast(`扫描完成：共 ${res.scanned} 本（新增 ${res.imported}，更新 ${res.updated}）`, 'ok')
    await load()
  } catch (e) {
    showToast(`导入失败：${e.message}`, 'err')
  } finally {
    importing.value = false
  }
}

async function toggleSub(b, val) {
  busyId.value = b.id
  try {
    await api.patch(`/api/books/${b.id}`, { is_subscribed: val })
    showToast(val ? `已开启《${b.title}》连载自动续更` : `已关闭《${b.title}》自动续更`, 'ok')
    await load()
  } catch (e) {
    showToast(e.message, 'err')
    await load()
  } finally {
    busyId.value = ''
  }
}

async function checkOne(b) {
  busyId.value = b.id
  try {
    const res = await api.post(`/api/subscriptions/${b.id}/check`)
    if (res.error) showToast(res.error, 'warn')
    else if (res.enqueued) {
      showToast(`发现 +${res.new_count} 集新内容，已创建原地续更任务`, 'ok')
      window.dispatchEvent(new Event('audiohub:tasks-changed'))
    } else if (res.already_active) {
      showToast('该书目已有正在进行的续更任务', 'info')
    } else {
      showToast(`《${b.title}》暂无新集（当前 ${res.platform_total} 集）`, 'info')
    }
    await load()
  } catch (e) {
    showToast(`检查失败：${e.message}`, 'err')
  } finally {
    busyId.value = ''
  }
}

async function checkAll() {
  checkingAll.value = true
  try {
    const res = await api.post('/api/subscriptions/check-all')
    const failed = res.results.filter(item => item.error).length
    showToast(`已检查 ${res.checked} 本，新增 ${res.enqueued} 个任务，${failed} 本检查失败`, failed ? 'warn' : 'info')
    if (res.enqueued) window.dispatchEvent(new Event('audiohub:tasks-changed'))
    await load()
  } catch (e) {
    showToast(`批量检查失败：${e.message}`, 'err')
  } finally {
    checkingAll.value = false
  }
}

async function syncAbs(b) {
  if (!window.confirm(`为《${b.title}》执行 ABS 章节追加吗？（会自动备份旧章节 JSON，不会触发重扫）`)) return
  busyId.value = b.id
  try {
    const res = await api.post(`/api/books/${b.id}/abs-chapters`)
    showToast(res.message || 'ABS 章节同步完成', 'ok')
    await load()
  } catch (e) {
    showToast(`ABS 补章失败：${e.message}`, 'err')
  } finally {
    busyId.value = ''
  }
}

async function removeRecord(b) {
  if (!window.confirm(`确定从书目列表移除《${b.title}》的登记记录吗？（仅删数据库记录，不会删除本地音频文件）`)) return
  busyId.value = b.id
  try {
    await api.del(`/api/books/${b.id}`)
    showToast('已移除书目记录（本地文件保留）', 'ok')
    await load()
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    busyId.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.audit { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-block: 6px; white-space: normal; }
.toggle-switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  width: 40px;
  height: 22px;
  padding: 2px;
  border-radius: 999px;
  border: 1px solid var(--border, rgba(148, 163, 184, 0.3));
  background: rgba(148, 163, 184, 0.25);
  cursor: pointer;
  transition: background 0.18s ease, border-color 0.18s ease;
}
.toggle-switch.on {
  background: var(--brand, #f97316);
  border-color: var(--brand, #f97316);
}
.toggle-switch:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.toggle-knob {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
  transform: translateX(0);
  transition: transform 0.18s ease;
}
.toggle-switch.on .toggle-knob {
  transform: translateX(18px);
}
</style>

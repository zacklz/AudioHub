<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">搜索资源</h1>
        <p class="page-subtitle">浏览热门榜单或全网搜索有声资源；点击封面或书名即可查看小说简介并一键下载</p>
      </div>
      <div class="btn-row" v-if="searched">
        <button class="btn" @click="showDiscover = !showDiscover">
          {{ showDiscover ? '收起热门榜单' : '浏览热门榜单' }}
        </button>
      </div>
    </div>

    <div class="card">
      <form class="search-bar" @submit.prevent="doSearch">
        <select v-model="src" class="select search-select">
          <option value="all">全部平台</option>
          <option value="xima">喜马拉雅</option>
          <option value="qqvip">QQ音乐</option>
          <option value="kw">酷我</option>
        </select>
        <input
          v-model="query"
          class="input search-input"
          placeholder="输入书名或演播者，如：灵境行者、青山"
        />
        <button type="submit" class="btn btn-primary search-submit" :disabled="loading || !query.trim()">
          {{ loading ? '搜索中…' : '搜索' }}
        </button>
      </form>
      <div class="btn-row mt-2" v-if="compareIds.length">
        <span class="small muted">已选 {{ compareIds.length }} 个版本（最多 4 个）：</span>
        <button class="btn btn-sm btn-primary" @click="showCompare = true">对比版本</button>
        <button class="btn btn-sm" @click="compareIds = []">清空</button>
      </div>
    </div>

    <!-- Non-blocking per-source error notice -->
    <div v-for="(err, s) in errors" :key="s" class="banner banner-warn mt-3">
      <strong>{{ sourceLabel(s) }}</strong> 搜索异常：{{ err }}（不影响其他平台展示）
    </div>

    <!-- Hot Audiobook Discovery & Rankings -->
    <div class="card mt-3" v-if="!searched || showDiscover">
      <div class="card-title" style="flex-wrap:wrap;gap:8px">
        <div class="btn-row" style="gap:8px">
          <span>热门有声书榜单</span>
          <div class="tab-pills">
            <button
              type="button"
              class="tab-pill"
              :class="{ active: discoverSource === 'xima' }"
              @click="switchDiscoverSource('xima')"
            >喜马拉雅</button>
            <button
              type="button"
              class="tab-pill"
              :class="{ active: discoverSource === 'qqvip' }"
              @click="switchDiscoverSource('qqvip')"
            >QQ音乐有声榜</button>
          </div>
        </div>
        <div class="tab-pills">
          <button
            v-for="t in currentDiscoverTabs"
            :key="t.key"
            type="button"
            class="tab-pill"
            :class="{ active: discoverTab === t.key }"
            @click="switchDiscoverTab(t.key)"
          >
            {{ t.label }}
          </button>
          <button type="button" class="btn btn-sm" :disabled="discoverLoading" @click="loadDiscover">
            {{ discoverLoading ? '加载中…' : '刷新' }}
          </button>
        </div>
      </div>

      <div class="tab-pills mb-3" v-if="discoverSource === 'xima' && discoverCategories.length">
        <button
          v-for="c in discoverCategories"
          :key="c.code"
          type="button"
          class="tab-pill"
          :class="{ active: discoverCategory === c.code }"
          @click="switchDiscoverCat(c.code)"
        >
          {{ c.name }}
        </button>
      </div>

      <div v-if="discoverError" class="banner banner-warn">{{ discoverError }}</div>
      <div v-else-if="discoverLoading && !discoverItems.length" class="empty-state">正在加载热门有声书榜单…</div>
      <div v-else-if="!discoverItems.length" class="empty-state">暂无榜单数据</div>
      <div v-else>
        <div class="discover-grid">
          <div v-for="it in discoverItems" :key="`${it.source}:${it.id}`" class="discover-card clickable-book" @click="selectedAlbum = it">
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
                  <span v-if="it.is_paid" class="badge badge-warn">VIP</span>
                  <span v-if="it.local_label || it.in_library" class="badge" :class="localBadgeClass(it)">{{ it.local_label || '已在库' }}</span>
                </div>
              </div>
              <div class="btn-row" @click.stop>
                <button class="btn btn-sm btn-primary" @click="selectedAlbum = it">查看</button>
                <button class="btn btn-sm" @click="searchTitleAcrossSources(it.title)">搜索</button>
              </div>
            </div>
          </div>
        </div>
        <div v-if="discoverTotal > 24" class="btn-row mt-3" style="justify-content:center">
          <button type="button" class="btn btn-sm" :disabled="discoverPage <= 1 || discoverLoading" @click="changeDiscoverPage(-1)">上一页</button>
          <span class="small muted">第 {{ discoverPage }} 页（共 {{ discoverTotal }} 本）</span>
          <button type="button" class="btn btn-sm" :disabled="discoverPage * 24 >= discoverTotal || discoverLoading" @click="changeDiscoverPage(1)">下一页</button>
        </div>
      </div>
    </div>

    <div class="card mt-3" v-if="searched">
      <div class="card-title" style="flex-wrap:wrap;gap:10px">
        <span>搜索结果（{{ displayedResults.length }}<template v-if="resultSourceTab !== 'all'"> / 共 {{ results.length }}</template> 条）</span>
        <div class="btn-row" style="gap:8px;flex-wrap:wrap">
          <div class="tab-pills">
            <button
              v-for="tab in resultSourceTabs"
              :key="tab.key"
              type="button"
              class="tab-pill"
              :class="{ active: resultSourceTab === tab.key }"
              @click="resultSourceTab = tab.key"
            >
              {{ tab.label }}（{{ tab.count }}）
            </button>
          </div>
          <select v-model="sortBy" class="select sort-select">
            <option value="smart">综合推荐（混排）</option>
            <option value="play_count">收听量高到低</option>
            <option value="episode_count">集数多到少</option>
            <option value="score">评分高到低</option>
            <option value="publish_date">最新上架</option>
          </select>
        </div>
      </div>
      <div v-if="!displayedResults.length" class="empty-state">
        {{ results.length ? '当前平台下暂无结果，可切换其他源 Tab 查看' : '未找到相关专辑，请更换关键词' }}
      </div>

      <!-- Desktop Table -->
      <div v-else class="desktop-table table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:44px">对比</th>
              <th>专辑</th>
              <th>平台</th>
              <th>演播</th>
              <th>集数</th>
              <th>上架</th>
              <th>播放量</th>
              <th>评分</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in displayedResults" :key="rowKey(item)">
              <td>
                <input
                  type="checkbox"
                  :checked="compareIds.includes(rowKey(item))"
                  :disabled="!compareIds.includes(rowKey(item)) && compareIds.length >= 4"
                  @change="toggleCompare(rowKey(item))"
                />
              </td>
              <td style="min-width:220px">
                <div class="clickable-book" style="display:flex;gap:10px;align-items:center" @click="selectedAlbum = item">
                  <img v-if="item.cover_url" :src="item.cover_url" class="cover-thumb" loading="lazy" />
                  <div style="min-width:0">
                    <div class="book-title-link" style="font-weight:600;word-break:break-word">{{ item.title }}</div>
                    <div class="small muted" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:340px" v-if="item.intro">
                      {{ item.intro }}
                    </div>
                    <div class="small muted" v-if="item.local_label || item.in_library">
                      <span class="badge" :class="localBadgeClass(item)">{{ item.local_label || '已在库' }}</span>
                    </div>
                  </div>
                </div>
              </td>
              <td><span class="badge badge-info">{{ sourceLabel(item.source) }}</span></td>
              <td class="small">{{ item.narrator || '-' }}</td>
              <td>{{ item.episode_count ?? '-' }}</td>
              <td class="small muted" style="white-space:nowrap">{{ item.publish_date || '-' }}</td>
              <td class="small" style="white-space:nowrap">{{ formatPlayCount(item.play_count, item.source) }}</td>
              <td class="small">{{ item.score ? item.score.toFixed(1) : '-' }}</td>
              <td style="white-space:nowrap">
                <button class="btn btn-sm btn-primary" @click="selectedAlbum = item">查看</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Mobile Cards -->
      <div v-if="displayedResults.length" class="mobile-cards">
        <div
          v-for="item in displayedResults"
          :key="'m-' + rowKey(item)"
          class="clickable-book"
          style="border:1px solid var(--border);border-radius:10px;padding:12px"
          @click="selectedAlbum = item"
        >
          <div style="display:flex;gap:10px">
            <img v-if="item.cover_url" :src="item.cover_url" class="cover-thumb" loading="lazy" />
            <div style="min-width:0;flex:1">
              <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:4px">
                <span class="badge badge-info">{{ sourceLabel(item.source) }}</span>
                <span v-if="item.local_label || item.in_library" class="badge" :class="localBadgeClass(item)">{{ item.local_label || '已在库' }}</span>
              </div>
              <div class="book-title-link" style="font-weight:600;word-break:break-word">{{ item.title }}</div>
              <div class="small muted mt-2">演播：{{ item.narrator || '-' }}</div>
            </div>
          </div>
          <div class="small muted mt-2" style="display:flex;flex-wrap:wrap;gap:10px">
            <span>集数 {{ item.episode_count ?? '-' }}</span>
            <span>播放 {{ formatPlayCount(item.play_count, item.source) }}</span>
            <span v-if="item.score">评分 {{ item.score.toFixed(1) }}</span>
            <span v-if="item.publish_date">{{ item.publish_date }}</span>
          </div>
          <div class="btn-row mt-2" style="justify-content:space-between" @click.stop>
            <label class="checkbox-row small">
              <input
                type="checkbox"
                :checked="compareIds.includes(rowKey(item))"
                :disabled="!compareIds.includes(rowKey(item)) && compareIds.length >= 4"
                @change="toggleCompare(rowKey(item))"
              />
              加入对比
            </label>
            <button class="btn btn-sm btn-primary" @click="selectedAlbum = item">查看</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Side-by-side Compare Modal -->
    <div v-if="showCompare" class="modal-backdrop" @click.self="showCompare = false">
      <div class="modal-panel">
        <div class="modal-header">
          <strong>版本并列对比（{{ compareItems.length }}）</strong>
          <button class="btn btn-sm" @click="showCompare = false">关闭</button>
        </div>
        <div class="modal-body table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>字段</th>
                <th v-for="c in compareItems" :key="rowKey(c)">
                  {{ sourceLabel(c.source) }} · {{ c.narrator || c.id }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr><td>标题</td><td v-for="c in compareItems" :key="'t-' + rowKey(c)">{{ c.title }}</td></tr>
              <tr><td>演播</td><td v-for="c in compareItems" :key="'n-' + rowKey(c)">{{ c.narrator || '-' }}</td></tr>
              <tr><td>集数</td><td v-for="c in compareItems" :key="'e-' + rowKey(c)">{{ c.episode_count ?? '-' }}</td></tr>
              <tr><td>上架日期</td><td v-for="c in compareItems" :key="'p-' + rowKey(c)">{{ c.publish_date || '-' }}</td></tr>
              <tr><td>播放量</td><td v-for="c in compareItems" :key="'pl-' + rowKey(c)">{{ formatPlayCount(c.play_count, c.source) }}</td></tr>
              <tr><td>评分</td><td v-for="c in compareItems" :key="'s-' + rowKey(c)">{{ c.score ? c.score.toFixed(1) : '-' }}</td></tr>
              <tr><td>在库状态</td><td v-for="c in compareItems" :key="'l-' + rowKey(c)">{{ c.local_label || (c.in_library ? '已在库' : '未入库') }}</td></tr>
              <tr>
                <td>操作</td>
                <td v-for="c in compareItems" :key="'a-' + rowKey(c)">
                  <button class="btn btn-sm btn-primary" @click="showCompare = false; selectedAlbum = c">查看</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <AlbumWorkflowModal
      v-if="selectedAlbum"
      :album="selectedAlbum"
      @close="selectedAlbum = null"
      @search-title="searchTitleAcrossSources"
    />
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { api, formatPlayCount, showToast, sourceLabel } from '../api/client'
import AlbumWorkflowModal from '../components/AlbumWorkflowModal.vue'

const route = useRoute()

const query = ref('')
const src = ref('all')
const loading = ref(false)
const searched = ref(false)
const results = ref([])
const resultSourceTab = ref('all')
const sortBy = ref('smart')
const errors = ref({})
const compareIds = ref([])
const showCompare = ref(false)
const selectedAlbum = ref(null)

const resultSourceTabs = computed(() => {
  const counts = { all: results.value.length, xima: 0, qqvip: 0, kw: 0 }
  for (const r of results.value) {
    if (r.source in counts) counts[r.source] += 1
  }
  return [
    { key: 'all', label: '全部源', count: counts.all },
    { key: 'xima', label: '喜马拉雅', count: counts.xima },
    { key: 'qqvip', label: 'QQ音乐', count: counts.qqvip },
    { key: 'kw', label: '酷我', count: counts.kw },
  ]
})

const displayedResults = computed(() => {
  const list = resultSourceTab.value === 'all'
    ? [...results.value]
    : results.value.filter((r) => r.source === resultSourceTab.value)
  const mode = sortBy.value
  list.sort((a, b) => {
    if (mode === 'play_count') {
      const ha = a.play_count != null ? 1 : 0
      const hb = b.play_count != null ? 1 : 0
      if (ha !== hb) return hb - ha
      const diff = Number(b.play_count || 0) - Number(a.play_count || 0)
      if (diff !== 0) return diff
      const epDiff = Number(b.episode_count || 0) - Number(a.episode_count || 0)
      if (epDiff !== 0) return epDiff
      return Number(b.smart_score || 0) - Number(a.smart_score || 0)
    }
    if (mode === 'episode_count') {
      const ha = a.episode_count != null ? 1 : 0
      const hb = b.episode_count != null ? 1 : 0
      if (ha !== hb) return hb - ha
      const diff = Number(b.episode_count || 0) - Number(a.episode_count || 0)
      if (diff !== 0) return diff
      return Number(b.play_count || 0) - Number(a.play_count || 0)
    }
    if (mode === 'score') {
      const ha = a.score ? 1 : 0
      const hb = b.score ? 1 : 0
      if (ha !== hb) return hb - ha
      const diff = Number(b.score || 0) - Number(a.score || 0)
      if (diff !== 0) return diff
      return Number(b.play_count || 0) - Number(a.play_count || 0)
    }
    if (mode === 'publish_date') {
      const pa = String(a.publish_date || '')
      const pb = String(b.publish_date || '')
      if (pa !== pb) return pb.localeCompare(pa)
      return Number(b.smart_score || 0) - Number(a.smart_score || 0)
    }
    const sDiff = Number(b.smart_score || 0) - Number(a.smart_score || 0)
    if (sDiff !== 0) return sDiff
    const pDiff = Number(b.play_count || 0) - Number(a.play_count || 0)
    if (pDiff !== 0) return pDiff
    return Number(b.episode_count || 0) - Number(a.episode_count || 0)
  })
  return list
})

const showDiscover = ref(true)
const discoverSource = ref('xima')
const discoverLoading = ref(false)
const discoverError = ref('')
const discoverTab = ref('hot')
const discoverCategory = ref('')
const discoverCategories = ref([])
const discoverItems = ref([])
const discoverPage = ref(1)
const discoverTotal = ref(0)
const ximaTabs = [
  { key: 'hot', label: '热门榜' },
  { key: 'classic', label: '经典榜' },
  { key: 'latest', label: '最新上架' },
]
const qqTabs = [
  { key: 'all', label: '有声总榜 Top100' },
  { key: 'novel', label: '小说精选（过滤少儿）' },
]
const currentDiscoverTabs = computed(() => (discoverSource.value === 'qqvip' ? qqTabs : ximaTabs))

async function loadDiscover() {
  discoverLoading.value = true
  discoverError.value = ''
  try {
    const res = await api.get(
      `/api/discover?source=${discoverSource.value}&tab=${discoverTab.value}&subcategory=${encodeURIComponent(discoverCategory.value)}&page=${discoverPage.value}`
    )
    discoverItems.value = res.items || []
    discoverTotal.value = Number(res.total || 0)
    if (res.categories?.length) discoverCategories.value = res.categories
  } catch (e) {
    discoverError.value = e.message || '加载榜单失败'
  } finally {
    discoverLoading.value = false
  }
}

function switchDiscoverSource(s) {
  if (discoverSource.value === s) return
  discoverSource.value = s
  discoverTab.value = s === 'qqvip' ? 'novel' : 'hot'
  discoverCategory.value = ''
  discoverPage.value = 1
  loadDiscover()
}

function switchDiscoverTab(tab) {
  discoverTab.value = tab
  discoverPage.value = 1
  loadDiscover()
}

function switchDiscoverCat(code) {
  discoverCategory.value = code
  discoverPage.value = 1
  loadDiscover()
}

function changeDiscoverPage(delta) {
  discoverPage.value = Math.max(1, discoverPage.value + delta)
  loadDiscover()
}

function searchTitleAcrossSources(title) {
  const cleanTitle = String(title || '').split(/[丨|｜]/)[0].trim()
  query.value = cleanTitle || String(title || '')
  src.value = 'all'
  doSearch()
}

onMounted(() => {
  const initQ = typeof route.query.q === 'string' ? route.query.q.trim() : ''
  if (initQ) {
    query.value = initQ
    src.value = 'all'
    doSearch()
  } else {
    loadDiscover()
  }
})

function rowKey(item) {
  return `${item.source}:${item.id}`
}

function localBadgeClass(item) {
  const s = item?.local_status
  if (s === 'staging') return 'badge-info'
  if (s === 'downloading') return 'badge-brand'
  return 'badge-ok'
}

function toggleCompare(k) {
  const idx = compareIds.value.indexOf(k)
  if (idx >= 0) compareIds.value.splice(idx, 1)
  else if (compareIds.value.length < 4) compareIds.value.push(k)
}

const compareItems = computed(() => results.value.filter((i) => compareIds.value.includes(rowKey(i))))

async function doSearch() {
  const q = query.value.trim()
  if (!q) return
  loading.value = true
  searched.value = true
  showDiscover.value = false
  resultSourceTab.value = src.value === 'all' ? 'all' : src.value
  errors.value = {}
  compareIds.value = []
  try {
    const res = await api.get(`/api/search?src=${src.value}&sort=${sortBy.value}&q=${encodeURIComponent(q)}`)
    results.value = res.results || []
    errors.value = res.errors || {}
  } catch (e) {
    showToast(`搜索失败：${e.message}`, 'err')
  } finally {
    loading.value = false
  }
}
</script>

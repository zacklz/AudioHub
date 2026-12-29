<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">书库追更</h1>
        <p class="page-subtitle">管理正式听书库书目、开启连载自动追更（每日 ≥10:00 检查）与 ABS 章节维护</p>
      </div>
      <div class="btn-row">
        <button class="btn" :disabled="importing" @click="importLibrary">
          {{ importing ? '扫描导入中…' : '扫描导入存量库' }}
        </button>
        <button class="btn btn-primary" :disabled="checkingAll" @click="checkAll">
          {{ checkingAll ? '检查中…' : '立即检查全部订阅' }}
        </button>
      </div>
    </div>

    <div class="banner banner-info" v-if="libraryRoot">
      正式听书库：<code>{{ libraryRoot }}</code> · 已登记 <strong>{{ books.length }}</strong> 本 · 已订阅续更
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
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, showToast, sourceLabel } from '../api/client'

const books = ref([])
const libraryRoot = ref('')
const absEnabled = ref(false)
const checkHour = ref(10)
const filter = ref('all')
const importing = ref(false)
const checkingAll = ref(false)
const busyId = ref('')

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
    const [bRes, sRes] = await Promise.all([api.get('/api/books'), api.get('/api/subscriptions')])
    books.value = bRes.books || []
    libraryRoot.value = bRes.library_root || ''
    absEnabled.value = Boolean(bRes.abs_enabled)
    checkHour.value = sRes.check_hour || 10
  } catch (e) {
    showToast(`加载书库失败：${e.message}`, 'err')
  }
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
    showToast(`已检查 ${res.checked} 本订阅，新建 ${res.enqueued} 个续更任务`, res.enqueued ? 'ok' : 'info')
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

<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">下载任务</h1>
        <p class="page-subtitle">勾选任务可批量管理；长篇有声书会自动分批暂停休息以防封号，到点后自动接着下</p>
      </div>
      <div class="btn-row">
        <select v-model="statusFilter" class="select" style="width:130px" @change="load">
          <option value="">全部状态</option>
          <option value="running">下载中</option>
          <option value="paused">已暂停</option>
          <option value="done">已完成</option>
          <option value="partial">部分完成</option>
          <option value="failed">失败</option>
          <option value="cancelled">已取消</option>
        </select>
        <button class="btn" @click="load">刷新</button>
      </div>
    </div>

    <!-- Concurrency Mode Strip -->
    <div class="card mb-3" style="padding:10px 14px">
      <div class="btn-row" style="justify-content:space-between">
        <div class="btn-row">
          <span
            class="badge"
            :class="concurrency.allow_same_source ? 'badge-warn' : 'badge-ok'"
          >
            {{ concurrency.allow_same_source ? '多部同时下载（高风控风险）' : '防风控逐本下载中' }}
          </span>
          <span class="small muted">
            <template v-if="concurrency.allow_same_source">
              已解除同平台排队限制，最多允许 {{ concurrency.global_max_concurrency }} 部同时下载
            </template>
            <template v-else>
              为降低封号/限流风险，同平台默认一次只下 1 本，其余自动排队
            </template>
          </span>
        </div>
        <div class="btn-row">
          <button
            v-if="!concurrency.allow_same_source"
            class="btn btn-sm"
            :disabled="togglingConcurrency"
            @click="showConcurrencyWarn = true"
          >
            开启同时多部下载
          </button>
          <button
            v-else
            class="btn btn-sm btn-primary"
            :disabled="togglingConcurrency"
            @click="setSameSourceConcurrency(false)"
          >
            {{ togglingConcurrency ? '切换中…' : '恢复逐本防风控' }}
          </button>
        </div>
      </div>
    </div>

    <!-- Batch action bar (safe actions directly visible; delete opens explicit modal) -->
    <div v-if="selectedIds.length" class="card mb-3" style="padding:10px 14px">
      <div class="btn-row" style="justify-content:space-between">
        <div class="btn-row">
          <strong class="small">已选择 {{ selectedIds.length }} 个任务</strong>
          <button class="btn btn-sm" @click="clearSelection">取消选择</button>
        </div>
        <div class="btn-row">
          <button class="btn btn-sm" @click="batchAction('pause')">批量暂停</button>
          <button class="btn btn-sm btn-primary" @click="batchAction('resume')">批量继续</button>
          <button class="btn btn-sm" @click="batchAction('cancel')">批量取消</button>
          <button class="btn btn-sm btn-danger" @click="openBatchDeleteModal">批量删除（{{ selectedIds.length }}）</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div v-if="!tasks.length" class="empty-state">暂无匹配任务</div>

      <!-- Desktop Table (streamlined 8 columns; destructive actions tucked under 更多) -->
      <div v-else class="desktop-table table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:40px">
                <input type="checkbox" :checked="allSelected" @change="toggleAll" />
              </th>
              <th style="min-width:220px">书名</th>
              <th style="width:86px">来源</th>
              <th style="width:86px">状态</th>
              <th style="min-width:140px">进度</th>
              <th style="width:116px">下载速度</th>
              <th style="width:120px">更新时间</th>
              <th style="width:168px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in tasks" :key="t.id">
              <td>
                <input type="checkbox" :checked="selectedSet.has(t.id)" @change="toggleOne(t.id)" />
              </td>
              <td>
                <router-link :to="`/tasks/${t.id}`"><strong>{{ t.title }}</strong></router-link>
                <div class="small muted mt-2" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
                  <span class="badge badge-muted">{{ typeLabel(t.task_type) }}</span>
                  <span v-if="t.params?.fallback_sources?.length" class="badge badge-muted">
                    +{{ t.params.fallback_sources.length }}备源
                  </span>
                  <span v-if="t.pause_reason">暂停原因：{{ pauseReasonLabel(t.pause_reason) }}</span>
                  <span v-if="t.next_resume_at">预计继续：{{ t.next_resume_at }}</span>
                </div>
              </td>
              <td>
                <span class="badge badge-info">{{ sourceLabel(t.source) }}</span>
              </td>
              <td><StatusBadge :status="t.status" /></td>
              <td>
                <div class="small" style="display:flex;justify-content:space-between;gap:6px">
                  <span>{{ t.done_episodes }} / {{ t.total_episodes }}</span>
                  <span v-if="t.failed_episodes > 0" style="color:var(--err);font-weight:600">
                    失败 {{ t.failed_episodes }}
                  </span>
                </div>
                <div class="progress-track mt-2">
                  <div class="progress-fill" :class="t.status === 'done' ? 'ok' : ''" :style="{ width: pct(t) + '%' }" />
                </div>
              </td>
              <td style="white-space:nowrap">
                <template v-if="t.status === 'running' || t.status === 'reconciling'">
                  <div class="small" style="font-weight:600;color:var(--brand)">
                    {{ formatSpeed(t.live_speed?.bytes_per_sec) }}
                  </div>
                  <div class="small muted">
                    <span v-if="t.live_speed?.ep_per_min">{{ t.live_speed.ep_per_min }} 集/分</span>
                    <span v-else>{{ speedProfileLabel(t.profile) }}</span>
                  </div>
                </template>
                <template v-else-if="t.status === 'created'">
                  <div class="small muted">排队等待中</div>
                  <div class="small muted">{{ queueHint(t) }}</div>
                </template>
                <template v-else>
                  <div class="small muted">{{ speedProfileLabel(t.profile) }}</div>
                </template>
              </td>
              <td class="small muted">{{ shortTime(t.updated_at) }}</td>
              <td style="white-space:nowrap">
                <div class="btn-row" style="flex-wrap:nowrap;gap:6px">
                  <button
                    v-if="t.status === 'running' || t.status === 'reconciling'"
                    class="btn btn-sm"
                    @click="action(t.id, 'pause')"
                  >暂停</button>
                  <button
                    v-else-if="t.status === 'created' || t.status === 'paused' || t.status === 'partial' || t.status === 'failed'"
                    class="btn btn-sm btn-primary"
                    @click="action(t.id, 'resume')"
                  >{{ t.status === 'created' ? '开始' : '继续' }}</button>
                  <router-link :to="`/tasks/${t.id}`" class="btn btn-sm">详情</router-link>
                  <button class="btn btn-sm" @click.stop="openMenu(t, $event)">更多 ▾</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Mobile Cards -->
      <div v-if="tasks.length" class="mobile-cards">
        <div class="btn-row mb-2" style="justify-content:space-between">
          <label class="checkbox-row small">
            <input type="checkbox" :checked="allSelected" @change="toggleAll" />
            全选（{{ tasks.length }}）
          </label>
        </div>
        <div
          v-for="t in tasks"
          :key="'m-' + t.id"
          style="border:1px solid var(--border);border-radius:10px;padding:12px"
        >
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
            <label class="checkbox-row" style="align-items:flex-start">
              <input type="checkbox" :checked="selectedSet.has(t.id)" @change="toggleOne(t.id)" style="margin-top:3px" />
              <div>
                <router-link :to="`/tasks/${t.id}`"><strong>{{ t.title }}</strong></router-link>
                <div class="small muted mt-2" style="display:flex;gap:6px;flex-wrap:wrap">
                  <span class="badge badge-info">{{ sourceLabel(t.source) }}</span>
                  <StatusBadge :status="t.status" />
                  <span>{{ t.done_episodes }}/{{ t.total_episodes }}集</span>
                  <span v-if="t.failed_episodes > 0" style="color:var(--err);font-weight:600">失败 {{ t.failed_episodes }}</span>
                  <span v-if="t.status === 'created'" class="muted">· {{ queueHint(t) }}</span>
                  <span v-if="(t.status === 'running' || t.status === 'reconciling') && t.live_speed?.bytes_per_sec" style="color:var(--brand);font-weight:600">
                    {{ formatSpeed(t.live_speed.bytes_per_sec) }}
                  </span>
                </div>
              </div>
            </label>
          </div>
          <div class="progress-track mt-2">
            <div class="progress-fill" :class="t.status === 'done' ? 'ok' : ''" :style="{ width: pct(t) + '%' }" />
          </div>
          <div class="btn-row mt-2" style="justify-content:space-between">
            <div class="btn-row" style="gap:6px">
              <button
                v-if="t.status === 'running' || t.status === 'reconciling'"
                class="btn btn-sm"
                @click="action(t.id, 'pause')"
              >暂停</button>
              <button
                v-else-if="t.status === 'created' || t.status === 'paused' || t.status === 'partial' || t.status === 'failed'"
                class="btn btn-sm btn-primary"
                @click="action(t.id, 'resume')"
              >{{ t.status === 'created' ? '开始' : '继续' }}</button>
              <router-link :to="`/tasks/${t.id}`" class="btn btn-sm">详情</router-link>
            </div>
            <button class="btn btn-sm" @click.stop="openMenu(t, $event)">更多 ▾</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Fixed-position More Action Menu -->
    <div
      v-if="menuState.task"
      class="action-menu"
      :style="{ top: menuState.top + 'px', left: menuState.left + 'px' }"
      @click.stop
    >
      <template v-if="menuState.task.status !== 'done' && menuState.task.status !== 'cancelled'">
        <button
          v-if="menuState.task.profile !== 'fast'"
          type="button"
          class="action-menu-item"
          @click="changeTaskSpeed(menuState.task, 'fast')"
        >
          切到极速模式
        </button>
        <button
          v-if="menuState.task.profile !== 'standard'"
          type="button"
          class="action-menu-item"
          @click="changeTaskSpeed(menuState.task, 'standard')"
        >
          切到标准模式
        </button>
        <button
          v-if="menuState.task.profile !== 'conservative'"
          type="button"
          class="action-menu-item"
          @click="changeTaskSpeed(menuState.task, 'conservative')"
        >
          切到稳健模式
        </button>
      </template>
      <button
        v-if="menuState.task.status !== 'done' && menuState.task.status !== 'cancelled'"
        type="button"
        class="action-menu-item warn"
        @click="cancelFromMenu(menuState.task)"
      >
        取消任务
      </button>
      <button
        type="button"
        class="action-menu-item danger"
        @click="openSingleDeleteModal(menuState.task)"
      >
        删除任务…
      </button>
    </div>

    <!-- Unified Safe Delete Confirmation Modal (always resets deleteFiles = false) -->
    <div v-if="deleteModal.open" class="modal-backdrop" @click.self="!deleteModal.busy && closeDeleteModal()">
      <div class="modal-panel narrow">
        <div class="modal-header">
          <strong style="color:var(--err)">
            {{ deleteModal.mode === 'batch' ? `确认删除 ${deleteModal.ids.length} 个任务` : '确认删除任务' }}
          </strong>
          <button class="btn btn-sm" :disabled="deleteModal.busy" @click="closeDeleteModal">关闭</button>
        </div>
        <div class="modal-body" style="display:flex;flex-direction:column;gap:12px">
          <div class="small" style="line-height:1.6">
            <template v-if="deleteModal.mode === 'single'">
              即将删除任务：<strong>{{ deleteModal.title }}</strong>
              <span v-if="deleteModal.isActive" class="muted">（下载中的任务会先自动停止）</span>
            </template>
            <template v-else>
              即将删除已选中的 <strong>{{ deleteModal.ids.length }}</strong> 个任务：{{ deleteModal.title }}
            </template>
          </div>

          <p v-if="deleteModal.keepFiles">补集和追更任务共用书库目录。此次仅删除任务记录，保留全部音频。</p>
          <label v-else class="checkbox-row" style="padding:10px;border:1px solid var(--border);border-radius:8px;background:var(--bg-subtle)">
            <input type="checkbox" v-model="deleteModal.deleteFiles" />
            <span>同时删除本地已下载文件夹与音频文件</span>
          </label>

          <div v-if="deleteModal.deleteFiles" class="banner banner-err" style="margin:0;line-height:1.6">
            <strong>高危提示：</strong>勾选后将<strong>永久删除</strong>对应下载目录中的全部已下载音频文件，且不可恢复！
          </div>
          <div v-else-if="!deleteModal.keepFiles" class="small muted">
            默认仅删除任务记录，保留本地已下载的音频文件夹。
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn" :disabled="deleteModal.busy" @click="closeDeleteModal">取消</button>
          <button class="btn btn-danger" :disabled="deleteModal.busy" @click="confirmDelete">
            {{ deleteModal.busy ? '删除中…' : (deleteModal.deleteFiles ? '删除任务并清理本地文件' : '仅删除任务') }}
          </button>
        </div>
      </div>
    </div>

    <ConcurrencyWarningModal
      v-if="showConcurrencyWarn"
      :max-concurrency="concurrency.global_max_concurrency"
      :busy="togglingConcurrency"
      @cancel="showConcurrencyWarn = false"
      @confirm="setSameSourceConcurrency(true)"
    />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api, showToast, sourceLabel } from '../api/client'
import ConcurrencyWarningModal from '../components/ConcurrencyWarningModal.vue'
import StatusBadge from '../components/StatusBadge.vue'

const tasks = ref([])
const statusFilter = ref('')
const selectedIds = ref([])
const concurrency = ref({ allow_same_source: false, global_max_concurrency: 2 })
const showConcurrencyWarn = ref(false)
const togglingConcurrency = ref(false)
let timer = null

const menuState = reactive({ task: null, top: 0, left: 0 })
const deleteModal = reactive({
  open: false,
  mode: 'single',
  ids: [],
  title: '',
  isActive: false,
  keepFiles: false,
  deleteFiles: false,
  busy: false,
})

const selectedSet = computed(() => new Set(selectedIds.value))
const allSelected = computed(() => tasks.value.length > 0 && selectedIds.value.length === tasks.value.length)

watch(
  () => selectedIds.value.length,
  (len) => {
    if (len === 0 && deleteModal.mode === 'batch' && !deleteModal.open) {
      deleteModal.deleteFiles = false
    }
  }
)

function clearSelection() {
  selectedIds.value = []
}

function toggleAll() {
  if (allSelected.value) {
    selectedIds.value = []
  } else {
    selectedIds.value = tasks.value.map((t) => t.id)
  }
}

function toggleOne(id) {
  const idx = selectedIds.value.indexOf(id)
  if (idx >= 0) selectedIds.value.splice(idx, 1)
  else selectedIds.value.push(id)
}

function closeMenu() {
  menuState.task = null
}

function openMenu(t, event) {
  if (menuState.task && menuState.task.id === t.id) {
    closeMenu()
    return
  }
  const rect = event.currentTarget.getBoundingClientRect()
  const menuW = 148
  const menuH = 88
  const left = Math.max(8, Math.min(window.innerWidth - menuW - 8, rect.right - menuW))
  const openUp = rect.bottom + menuH + 8 > window.innerHeight
  const top = openUp ? Math.max(8, rect.top - menuH - 4) : rect.bottom + 4
  menuState.task = t
  menuState.left = Math.round(left)
  menuState.top = Math.round(top)
}

function shortTime(val) {
  const s = String(val || '')
  return s.length >= 16 ? s.slice(5, 16) : (s || '-')
}

function typeLabel(t) {
  return ({ download: '全量', trial: '抽检', incremental: '更新', repair: '补集' })[t] || t
}

function pct(t) {
  if (!t.total_episodes) return 0
  return Math.min(100, (t.done_episodes / t.total_episodes) * 100)
}

function formatSpeed(bps) {
  const n = Number(bps || 0)
  if (!Number.isFinite(n) || n <= 0) return '测速中…'
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB/s`
  if (n >= 1024) return `${Math.round(n / 1024)} KB/s`
  return `${Math.round(n)} B/s`
}

function speedProfileLabel(p) {
  return ({ fast: '极速模式', conservative: '稳健模式', standard: '标准模式', custom: '自定义' })[p] || (p || '-')
}

function pauseReasonLabel(r) {
  return ({
    max_per_run: '阶段自动休息',
    daily_quota: '今日配额已满',
    risk_cooldown: '触发限流风控',
    chapter_permission: '章节未授权，请核对账号后手动继续',
    auth_expired: '登录态失效',
    user: '手动暂停',
    shutdown: '重启暂停待恢复',
  })[r] || r
}

function queueHint(t) {
  if (!concurrency.value.allow_same_source) {
    const busySame = tasks.value.some(
      (other) => other.id !== t.id && other.source === t.source && (other.status === 'running' || other.status === 'reconciling')
    )
    if (busySame) return '防风控，等待同平台前序完成'
  }
  return '等待空闲下载通道'
}

async function setSameSourceConcurrency(enable) {
  togglingConcurrency.value = true
  try {
    await api.put('/api/settings', {
      settings: { allow_same_source_concurrency: enable },
    })
    showConcurrencyWarn.value = false
    concurrency.value.allow_same_source = enable
    showToast(
      enable ? '已开启同平台同时多部下载（请注意风控风险）' : '已恢复同平台防风控逐本下载',
      enable ? 'warn' : 'ok'
    )
    await load()
  } catch (e) {
    showToast(`切换失败：${e.message}`, 'err')
  } finally {
    togglingConcurrency.value = false
  }
}

async function load() {
  const qs = statusFilter.value ? `?status=${statusFilter.value}` : ''
  try {
    const res = await api.get(`/api/tasks${qs}`)
    tasks.value = res.tasks || []
    if (res.concurrency) {
      concurrency.value = res.concurrency
    }
    window.dispatchEvent(new Event('audiohub:tasks-changed'))
    const valid = new Set(tasks.value.map((t) => t.id))
    selectedIds.value = selectedIds.value.filter((id) => valid.has(id))
  } catch (e) {
    showToast(`加载失败：${e.message}`, 'err')
  }
}

async function action(id, act) {
  try {
    await api.post(`/api/tasks/${id}/${act}`)
    showToast(act === 'pause' ? '已请求暂停' : '已开始下载', 'ok')
    load()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function changeTaskSpeed(t, nextProfile) {
  closeMenu()
  try {
    await api.patch(`/api/tasks/${t.id}/speed`, { profile: nextProfile })
    showToast(`已切换为${speedProfileLabel(nextProfile)}（下一批自动生效）`, 'ok')
    load()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function cancelFromMenu(t) {
  closeMenu()
  try {
    await api.post(`/api/tasks/${t.id}/cancel`)
    showToast('任务已取消', 'ok')
    load()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

function openSingleDeleteModal(t) {
  closeMenu()
  deleteModal.open = true
  deleteModal.mode = 'single'
  deleteModal.keepFiles = ['repair', 'incremental'].includes(t.task_type)
  deleteModal.ids = [t.id]
  deleteModal.title = t.title
  deleteModal.isActive = t.status === 'running' || t.status === 'reconciling'
  deleteModal.deleteFiles = false
  deleteModal.busy = false
}

function openBatchDeleteModal() {
  if (!selectedIds.value.length) return
  closeMenu()
  const picked = tasks.value.filter((t) => selectedSet.value.has(t.id))
  const previewNames = picked.slice(0, 2).map((t) => `「${t.title}」`).join('、')
  const suffix = picked.length > 2 ? ` 等 ${picked.length} 项` : ''
  deleteModal.open = true
  deleteModal.mode = 'batch'
  deleteModal.keepFiles = picked.some(t => ['repair', 'incremental'].includes(t.task_type))
  deleteModal.ids = [...selectedIds.value]
  deleteModal.title = `${previewNames}${suffix}`
  deleteModal.isActive = picked.some((t) => t.status === 'running' || t.status === 'reconciling')
  deleteModal.deleteFiles = false
  deleteModal.busy = false
}

function closeDeleteModal() {
  deleteModal.open = false
  deleteModal.deleteFiles = false
  deleteModal.ids = []
  deleteModal.busy = false
}

async function confirmDelete() {
  if (!deleteModal.ids.length || deleteModal.busy) return
  deleteModal.busy = true
  try {
    if (deleteModal.mode === 'single') {
      const tid = deleteModal.ids[0]
      await api.del(`/api/tasks/${tid}?delete_files=${deleteModal.deleteFiles ? 'true' : 'false'}`)
      selectedIds.value = selectedIds.value.filter((id) => id !== tid)
      showToast(deleteModal.deleteFiles ? '已删除任务并清理本地文件' : '任务已删除（本地文件已保留）', 'ok')
    } else {
      const res = await api.post('/api/tasks/batch', {
        action: 'delete',
        task_ids: deleteModal.ids,
        delete_files: deleteModal.deleteFiles,
      })
      selectedIds.value = []
      showToast(`已删除 ${res.ok} 个任务`, 'ok')
    }
    closeDeleteModal()
    await load()
  } catch (e) {
    showToast(`删除失败：${e.message}`, 'err')
  } finally {
    deleteModal.busy = false
  }
}

async function batchAction(act) {
  if (!selectedIds.value.length) return
  try {
    const res = await api.post('/api/tasks/batch', {
      action: act,
      task_ids: selectedIds.value,
      delete_files: false,
    })
    showToast(`已处理 ${res.ok} 个任务`, 'ok')
    load()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

function onKeyDown(e) {
  if (e.key === 'Escape') closeMenu()
}

onMounted(() => {
  load()
  timer = window.setInterval(load, 5000)
  window.addEventListener('click', closeMenu)
  window.addEventListener('scroll', closeMenu, true)
  window.addEventListener('keydown', onKeyDown)
})
onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
  window.removeEventListener('click', closeMenu)
  window.removeEventListener('scroll', closeMenu, true)
  window.removeEventListener('keydown', onKeyDown)
})
</script>

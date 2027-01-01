<template>
  <div>
    <div class="page-header">
      <div>
        <div class="btn-row" style="margin-bottom:4px">
          <router-link to="/tasks" class="small muted">← 返回任务列表</router-link>
        </div>
        <h1 class="page-title">{{ task?.title || '任务详情' }}</h1>
        <p class="page-subtitle" v-if="task">
          <span class="badge badge-info">{{ sourceLabel(task.source) }}</span>
          <StatusBadge :status="task.status" style="margin-left:6px" />
          <span style="margin-left:8px">专辑 ID：{{ task.album_id }}</span>
        </p>
      </div>
      <div class="btn-row" v-if="task">
        <button v-if="isRunning" class="btn" @click="doAction('pause')">暂停</button>
        <button v-if="canResume" class="btn btn-primary" @click="doAction('resume')">继续下载</button>
        <button v-if="task.task_type !== 'repair' && task.failed_episodes > 0 && !isRunning" class="btn" @click="retryAll">重试全部失败集</button>
        <button v-if="task.status !== 'done' && task.status !== 'cancelled'" class="btn btn-danger-outline" @click="confirmCancel">取消任务</button>
        <button class="btn btn-danger" @click="confirmDelete">删除任务</button>
      </div>
    </div>

    <div v-if="task?.last_error" class="banner banner-err">{{ task.last_error }}</div>
    <div v-if="task?.next_resume_at" class="banner banner-warn">
      已达到单轮或日限额，将于 <strong>{{ task.next_resume_at }}</strong> 自动继续下载。
    </div>

    <div v-if="task" class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:6px">
        <strong>总进度：{{ task.done_episodes }} / {{ task.total_episodes }} 集</strong>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="small muted">
            失败/未完成 {{ task.failed_episodes }} 集 · 限速档 {{ speedLabel(task.profile) }} · 集间隔 {{ task.params?.sleep_sec ?? '-' }}s · 并发 {{ task.params?.cdn_workers ?? 1 }}
          </span>
          <div v-if="task.status !== 'done' && task.status !== 'cancelled'" class="btn-row">
            <button
              v-for="opt in [
                { key: 'fast', label: '极速' },
                { key: 'standard', label: '标准' },
                { key: 'conservative', label: '稳健' },
              ]"
              :key="opt.key"
              class="btn btn-sm"
              :class="task.profile === opt.key ? 'btn-primary' : ''"
              :disabled="switchingSpeed"
              @click="changeSpeed(opt.key)"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>
      </div>
      <div class="progress-track">
        <div class="progress-fill" :class="task.status === 'done' ? 'ok' : ''" :style="{ width: progressPct + '%' }" />
      </div>
    </div>

    <!-- Episodes Table -->
    <div class="card" v-if="task">
      <div class="card-title">
        <span>分集明细（{{ filteredEpisodes.length }} / {{ episodes.length }}）</span>
        <div class="btn-row">
          <button class="btn btn-sm" :class="epFilter === 'all' ? 'btn-primary' : ''" @click="epFilter = 'all'">全部</button>
          <button class="btn btn-sm" :class="epFilter === 'failed' ? 'btn-primary' : ''" @click="epFilter = 'failed'">未完成/失败</button>
          <button class="btn btn-sm" :class="epFilter === 'short' ? 'btn-primary' : ''" @click="epFilter = 'short'">短集告警</button>
          <button class="btn btn-sm" :class="epFilter === 'done' ? 'btn-primary' : ''" @click="epFilter = 'done'">已完成</button>
        </div>
      </div>

      <div v-if="!filteredEpisodes.length" class="empty-state">当前筛选下无分集记录</div>
      <div v-else class="table-wrap" style="max-height:420px;overflow-y:auto">
        <table class="data-table">
          <thead>
            <tr><th>集号</th><th>标题</th><th>状态</th><th>体积</th><th>时长</th><th>重试</th><th>错误信息</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="ep in filteredEpisodes" :key="ep.ep_index">
              <td>#{{ ep.ep_index }}</td>
              <td style="min-width:180px">{{ ep.title }}</td>
              <td>
                <span v-if="ep.done && ep.short_warn" class="badge badge-warn">完成·短集</span>
                <span v-else-if="ep.done" class="badge badge-ok">已完成</span>
                <span v-else-if="ep.attempts > 0" class="badge badge-err">失败</span>
                <span v-else class="badge badge-muted">待下载</span>
              </td>
              <td class="small">{{ formatBytes(ep.file_size) }}</td>
              <td class="small">{{ formatDuration(ep.duration_sec) }}</td>
              <td class="small">{{ ep.attempts }}</td>
              <td class="small" style="color:var(--err);max-width:220px;word-break:break-word">{{ ep.last_error || '' }}</td>
              <td>
                <button v-if="task.task_type !== 'repair'" class="btn btn-sm" @click="retrySingle(ep.ep_index)">重下</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Redacted Logs -->
    <div class="card">
      <div class="card-title">
        <span>任务日志（已脱敏，最近 {{ logs.length }} 行）</span>
        <button class="btn btn-sm" @click="loadLogs">刷新日志</button>
      </div>
      <div class="log-box">
        <div v-if="!logs.length" class="muted">暂无日志</div>
        <div v-for="l in logs" :key="l.id" class="log-line" :class="l.level">
          [{{ l.created_at }}] [{{ l.level }}] {{ l.message }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, formatBytes, formatDuration, showToast, sourceLabel } from '../api/client'
import StatusBadge from '../components/StatusBadge.vue'

const route = useRoute()
const router = useRouter()
const taskId = computed(() => String(route.params.id))
const task = ref(null)
const logs = ref([])
const epFilter = ref('all')
const switchingSpeed = ref(false)
let timer = null

function speedLabel(p) {
  return ({ fast: '极速模式', standard: '标准模式', conservative: '稳健模式', custom: '自定义' })[p] || (p || '-')
}

const episodes = computed(() => task.value?.episodes || [])
const isRunning = computed(() => ['running', 'reconciling', 'probing'].includes(task.value?.status))
const canResume = computed(() => ['paused', 'partial', 'failed'].includes(task.value?.status))
const progressPct = computed(() => {
  if (!task.value?.total_episodes) return 0
  return Math.min(100, (task.value.done_episodes / task.value.total_episodes) * 100)
})

const filteredEpisodes = computed(() => {
  if (epFilter.value === 'failed') return episodes.value.filter((e) => !e.done)
  if (epFilter.value === 'short') return episodes.value.filter((e) => e.short_warn)
  if (epFilter.value === 'done') return episodes.value.filter((e) => e.done)
  return episodes.value
})

async function loadTask() {
  try {
    task.value = await api.get(`/api/tasks/${taskId.value}`)
  } catch (e) {
    showToast(`加载任务失败：${e.message}`, 'err')
  }
}

async function loadLogs() {
  try {
    const res = await api.get(`/api/tasks/${taskId.value}/logs?limit=200`)
    logs.value = res.logs || []
  } catch {
    // ignore transient
  }
}

async function doAction(act) {
  try {
    await api.post(`/api/tasks/${taskId.value}/${act}`)
    showToast('操作已提交', 'ok')
    await loadTask()
    await loadLogs()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function changeSpeed(nextProfile) {
  if (!task.value || task.value.profile === nextProfile) return
  switchingSpeed.value = true
  try {
    await api.patch(`/api/tasks/${taskId.value}/speed`, { profile: nextProfile })
    showToast(`已切换为${speedLabel(nextProfile)}（下一批立即生效）`, 'ok')
    await loadTask()
    await loadLogs()
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    switchingSpeed.value = false
  }
}

function confirmCancel() {
  if (window.confirm('确定要取消该任务吗？（已下载文件不会被删除）')) {
    doAction('cancel')
  }
}

async function confirmDelete() {
  if (!window.confirm('确定直接删除该任务记录吗？（已下载的本地文件将保留）')) return
  try {
    await api.del(`/api/tasks/${taskId.value}`)
    showToast('任务已删除', 'ok')
    router.replace('/tasks')
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function retryAll() {
  try {
    await api.post(`/api/tasks/${taskId.value}/retry`, {})
    showToast('已重置失败集并重新加入下载队列', 'ok')
    await loadTask()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function retrySingle(epIdx) {
  try {
    await api.post(`/api/tasks/${taskId.value}/retry`, { episodes: [epIdx] })
    showToast(`已将第 #${epIdx} 集加入重下队列`, 'ok')
    await loadTask()
  } catch (e) {
    showToast(e.message, 'err')
  }
}

onMounted(() => {
  loadTask()
  loadLogs()
  timer = window.setInterval(() => {
    if (isRunning.value) {
      loadTask()
      loadLogs()
    }
  }, 4000)
})

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})
</script>

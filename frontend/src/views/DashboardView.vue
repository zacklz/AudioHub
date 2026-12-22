<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">仪表盘</h1>
        <p class="page-subtitle">三源账号健康、进行中任务进度与存储概况</p>
      </div>
      <div class="btn-row">
        <router-link to="/search" class="btn btn-primary">搜索资源</router-link>
        <button class="btn" :disabled="loading" @click="load">{{ loading ? '刷新中…' : '刷新' }}</button>
      </div>
    </div>

    <div v-if="error" class="banner banner-err">{{ error }}</div>

    <!-- Unresolved alerts -->
    <div v-for="al in data.alerts" :key="al.id" class="banner" :class="al.severity === 'error' ? 'banner-err' : 'banner-warn'">
      <strong>{{ al.event_type }}</strong>：{{ al.payload?.message || al.payload?.warning || '请检查账号或系统状态' }}
      <span class="small muted" style="margin-left:8px">{{ al.created_at }}</span>
    </div>

    <!-- Top stats -->
    <div class="grid-4 mb-3">
      <div class="card stat-card">
        <div class="stat-label">活跃 / 暂停任务</div>
        <div class="stat-val">{{ data.active_tasks.length }}</div>
        <div class="stat-sub">每账号串行队列</div>
      </div>
      <div class="card stat-card">
        <div class="stat-label">近 7 天已完成</div>
        <div class="stat-val">{{ doneLast7 }}</div>
        <div class="stat-sub">共 {{ data.recent_completed.length }} 条记录</div>
      </div>
      <div class="card stat-card">
        <div class="stat-label">已下载目录</div>
        <div class="stat-val">{{ data.staging_count }}</div>
        <div class="stat-sub">成品听书库 {{ data.library_count }} 本</div>
      </div>
      <div class="card stat-card">
        <div class="stat-label">可用磁盘空间</div>
        <div class="stat-val">{{ data.disk ? `${data.disk.free_gb} GB` : '-' }}</div>
        <div class="stat-sub" v-if="data.disk">已用 {{ data.disk.used_percent }}%（共 {{ data.disk.total_gb }} GB）</div>
      </div>
    </div>

    <!-- Source health cards -->
    <div class="card">
      <div class="card-title">
        <span>三源账号健康</span>
        <router-link to="/accounts" class="small" style="color:var(--brand)">管理账号 →</router-link>
      </div>
      <div class="grid-3">
        <div v-for="s in data.sources" :key="s.name" style="border:1px solid var(--border);border-radius:10px;padding:12px">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>{{ s.display_name }}</strong>
            <StatusBadge :status="s.health?.status || 'unknown'" />
          </div>
          <div class="small muted mt-2">{{ s.health?.message || '尚未检测' }}</div>
          <div v-if="s.quota" class="mt-2">
            <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px">
              <span>今日配额</span>
              <strong>{{ s.quota.download_count }} / {{ s.quota.daily_limit }}</strong>
            </div>
            <div class="progress-track">
              <div
                class="progress-fill"
                :class="s.quota.download_count >= s.quota.daily_limit ? 'warn' : 'ok'"
                :style="{ width: Math.min(100, (s.quota.download_count / Math.max(1, s.quota.daily_limit)) * 100) + '%' }"
              />
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Active Tasks -->
    <div class="card">
      <div class="card-title">
        <span>进行中 / 暂停任务</span>
        <router-link to="/tasks" class="small" style="color:var(--brand)">全部任务 →</router-link>
      </div>
      <div v-if="!data.active_tasks.length" class="empty-state">当前没有活跃下载任务</div>
      <div v-else style="display:flex;flex-direction:column;gap:12px">
        <div
          v-for="t in data.active_tasks"
          :key="t.id"
          style="border:1px solid var(--border);border-radius:10px;padding:12px 14px"
        >
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <span class="badge badge-info">{{ sourceLabel(t.source) }}</span>
              <router-link :to="`/tasks/${t.id}`"><strong>{{ t.title }}</strong></router-link>
              <StatusBadge :status="t.status" />
              <span v-if="t.pause_reason" class="badge badge-warn">{{ pauseReasonLabel(t.pause_reason) }}</span>
            </div>
            <div class="small muted">
              {{ t.done_episodes }} / {{ t.total_episodes }} 集
              <span v-if="t.eta_minutes > 0 && t.status === 'running'"> · 预计剩 {{ formatEta(t.eta_minutes) }}</span>
            </div>
          </div>
          <div class="progress-track mt-2">
            <div class="progress-fill" :style="{ width: pct(t) + '%' }" />
          </div>
          <div class="small muted mt-2" style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px">
            <span>限速档：{{ t.profile }} · 集间隔 {{ t.params?.sleep_sec ?? '-' }}s</span>
            <span v-if="t.next_resume_at">预计自动继续：{{ t.next_resume_at }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Recent Completed -->
    <div class="card">
      <div class="card-title"><span>近 7 天完成</span></div>
      <div v-if="!data.recent_completed.length" class="empty-state">近 7 天暂无完成记录</div>
      <div v-else class="table-wrap">
        <table class="data-table">
          <thead><tr><th>书名</th><th>来源</th><th>状态</th><th>进度</th><th>更新时间</th></tr></thead>
          <tbody>
            <tr v-for="t in data.recent_completed" :key="t.id">
              <td><router-link :to="`/tasks/${t.id}`"><strong>{{ t.title }}</strong></router-link></td>
              <td>{{ sourceLabel(t.source) }}</td>
              <td><StatusBadge :status="t.status" /></td>
              <td>{{ t.done_episodes }} / {{ t.total_episodes }}</td>
              <td class="small muted">{{ t.updated_at }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { api, sourceLabel } from '../api/client'
import StatusBadge from '../components/StatusBadge.vue'

const loading = ref(false)
const error = ref('')
const data = reactive({
  active_tasks: [],
  recent_completed: [],
  sources: [],
  disk: null,
  staging_count: 0,
  library_count: 0,
  alerts: [],
})

let timer = null

const doneLast7 = computed(() => data.recent_completed.filter((t) => t.status === 'done').length)

function pct(t) {
  if (!t.total_episodes) return 0
  return Math.min(100, (t.done_episodes / t.total_episodes) * 100)
}

function pauseReasonLabel(r) {
  return ({
    user: '手动暂停',
    daily_quota: '日配额上限',
    risk_cooldown: '风控冷却暂停',
    auth_expired: '登录态失效',
    max_per_run: '单轮上限',
  })[r] || r
}

function formatEta(mins) {
  if (mins >= 60) return `${Math.floor(mins / 60)}时${Math.round(mins % 60)}分`
  return `${Math.round(mins)}分`
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res = await api.get('/api/dashboard')
    Object.assign(data, res)
  } catch (e) {
    error.value = e.message || '加载仪表盘失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  load()
  timer = window.setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})
</script>

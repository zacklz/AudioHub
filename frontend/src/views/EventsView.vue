<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">事件与通知日志</h1>
        <p class="page-subtitle">所有事件载荷均自动脱敏，通知投递结果逐条留痕</p>
      </div>
      <div class="btn-row">
        <select v-model="typeFilter" class="select" style="width:170px" @change="load">
          <option value="">全部事件</option>
          <option value="task.completed">task.completed</option>
          <option value="task.partial">task.partial</option>
          <option value="task.failed">task.failed</option>
          <option value="task.paused">task.paused</option>
          <option value="account.expired">account.expired</option>
          <option value="system.warning">system.warning</option>
          <option value="system.test">system.test</option>
        </select>
        <button class="btn" @click="load">刷新</button>
      </div>
    </div>

    <div class="card">
      <div v-if="!events.length" class="empty-state">暂无事件记录</div>
      <div v-else class="table-wrap">
        <table class="data-table">
          <thead><tr><th>时间</th><th>事件类型</th><th>级别</th><th>内容摘要</th><th>通知状态</th></tr></thead>
          <tbody>
            <tr v-for="ev in events" :key="ev.id">
              <td class="small muted" style="white-space:nowrap">{{ ev.created_at }}</td>
              <td><code>{{ ev.event_type }}</code></td>
              <td><span class="badge" :class="sevCls(ev.severity)">{{ ev.severity }}</span></td>
              <td class="small" style="max-width:420px;word-break:break-word">
                {{ summary(ev.payload) }}
              </td>
              <td>
                <StatusBadge :status="ev.notify_status" />
                <div v-if="ev.notify_error" class="small" style="color:var(--err);max-width:220px;word-break:break-word">
                  {{ ev.notify_error }}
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
import { onMounted, ref } from 'vue'
import { api, showToast } from '../api/client'
import StatusBadge from '../components/StatusBadge.vue'

const events = ref([])
const typeFilter = ref('')

function sevCls(sev) {
  if (sev === 'error') return 'badge-err'
  if (sev === 'warning') return 'badge-warn'
  return 'badge-muted'
}

function summary(p) {
  if (!p) return ''
  const parts = []
  if (p.title) parts.push(`《${p.title}》`)
  if (p.source) parts.push(p.source)
  if (p.done !== undefined && p.total !== undefined) parts.push(`${p.done}/${p.total}集`)
  if (p.reason) parts.push(p.reason)
  if (p.message) parts.push(p.message)
  if (p.warning) parts.push(p.warning)
  return parts.join(' · ') || JSON.stringify(p)
}

async function load() {
  const qs = typeFilter.value ? `?event_type=${typeFilter.value}&limit=100` : '?limit=100'
  try {
    const res = await api.get(`/api/events${qs}`)
    events.value = res.events || []
  } catch (e) {
    showToast(e.message, 'err')
  }
}

onMounted(load)
</script>

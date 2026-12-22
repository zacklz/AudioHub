<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">账号健康与扫码登录</h1>
        <p class="page-subtitle">喜马拉雅与 QQ 音乐独立托管凭据（0600 权限），零依赖外部容器</p>
      </div>
      <button class="btn btn-primary" :disabled="checking" @click="load(true)">
        {{ checking ? '检测中…' : '立即检测全部登录态' }}
      </button>
    </div>

    <div class="grid-3">
      <div v-for="s in sources" :key="s.name" class="card" style="margin-top:0">
        <div class="card-title">
          <span>{{ s.display_name }}</span>
          <StatusBadge :status="s.health?.status || 'unknown'" />
        </div>
        <div class="small muted">{{ s.health?.message || '尚未检测' }}</div>
        <div class="small muted mt-2" v-if="s.health?.checked_at">上次检测：{{ s.health.checked_at }}</div>

        <div v-if="s.quota" class="mt-3">
          <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span>今日配额（{{ s.quota.usage_date }}）</span>
            <strong>{{ s.quota.download_count }} / {{ s.quota.daily_limit }}</strong>
          </div>
          <div class="progress-track">
            <div
              class="progress-fill ok"
              :style="{ width: Math.min(100, (s.quota.download_count / Math.max(1, s.quota.daily_limit)) * 100) + '%' }"
            />
          </div>
          <div class="field-hint">今日取链请求：{{ s.quota.fetch_count }} 次（达到上限后次日 00:05 自动继续）</div>
        </div>

        <div class="btn-row mt-4">
          <template v-if="s.name === 'xima'">
            <button class="btn btn-primary btn-sm" @click="openQr('xima', 'xima')">扫码登录</button>
          </template>
          <template v-else-if="s.name === 'qqvip'">
            <button class="btn btn-primary btn-sm" @click="openQr('qqvip', 'qq')">QQ 扫码</button>
            <button class="btn btn-sm" @click="openQr('qqvip', 'wx')">微信扫码</button>
            <button class="btn btn-sm" :disabled="refreshingQq" @click="refreshQq">
              {{ refreshingQq ? '刷新中…' : '刷新凭据' }}
            </button>
          </template>
          <template v-else>
            <span class="small muted">免登录直连可用</span>
          </template>
        </div>
      </div>
    </div>

    <div class="card mt-4">
      <div class="card-title"><span>近期失效告警历史（account.expired）</span></div>
      <div v-if="!expiredEvents.length" class="empty-state">暂无登录态失效告警记录</div>
      <div v-else class="table-wrap">
        <table class="data-table">
          <thead><tr><th>时间</th><th>来源</th><th>详情</th><th>通知状态</th></tr></thead>
          <tbody>
            <tr v-for="ev in expiredEvents" :key="ev.id">
              <td class="small muted">{{ ev.created_at }}</td>
              <td>{{ sourceLabel(ev.payload?.source || '') }}</td>
              <td class="small">{{ ev.payload?.message }}</td>
              <td><StatusBadge :status="ev.notify_status" /></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <QrLoginModal
      v-if="qrModal.open"
      :source="qrModal.source"
      :login-type="qrModal.loginType"
      @close="qrModal.open = false"
      @success="onQrSuccess"
    />
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api, showToast, sourceLabel } from '../api/client'
import QrLoginModal from '../components/QrLoginModal.vue'
import StatusBadge from '../components/StatusBadge.vue'

const sources = ref([])
const expiredEvents = ref([])
const checking = ref(false)
const refreshingQq = ref(false)
const qrModal = reactive({ open: false, source: 'xima', loginType: 'qq' })

function openQr(source, loginType) {
  qrModal.source = source
  qrModal.loginType = loginType
  qrModal.open = true
}

async function load(check = false) {
  if (check) checking.value = true
  try {
    const [sr, ev] = await Promise.all([
      api.get(`/api/sources${check ? '?check=true' : ''}`),
      api.get('/api/events?event_type=account.expired&limit=20'),
    ])
    sources.value = sr.sources || []
    expiredEvents.value = ev.events || []
    if (check) showToast('账号健康检测完成', 'ok')
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    checking.value = false
  }
}

async function refreshQq() {
  refreshingQq.value = true
  try {
    const res = await api.post('/api/sources/qqvip/refresh')
    showToast(res.message, res.ok ? 'ok' : 'warn')
    await load(false)
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    refreshingQq.value = false
  }
}

function onQrSuccess() {
  qrModal.open = false
  load(false)
}

onMounted(() => load(false))
</script>

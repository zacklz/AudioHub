<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">账号健康与扫码登录</h1>
        <p class="page-subtitle">
          喜马拉雅与 QQ 音乐独立托管凭据 ·
          {{ healthCheckHours > 0 ? `每 ${healthCheckHours} 小时自动监测，异常自动推送` : '自动监测已关闭' }}
        </p>
      </div>
      <div class="btn-row">
        <select v-model.number="healthCheckHours" class="select" style="width:auto" @change="saveHealthInterval">
          <option :value="0">自动监测：关闭</option>
          <option :value="1">每 1 小时监测</option>
          <option :value="3">每 3 小时监测</option>
          <option :value="6">每 6 小时监测</option>
          <option :value="12">每 12 小时监测</option>
          <option :value="24">每 24 小时监测</option>
        </select>
        <button class="btn btn-primary" :disabled="checking" @click="checkNow">
          {{ checking ? '检测中…' : '立即检测' }}
        </button>
      </div>
    </div>

    <div class="grid-3">
      <div v-for="s in sources" :key="s.name" class="card" style="margin-top:0">
        <div class="card-title">
          <span>{{ s.display_name }}</span>
          <StatusBadge :status="s.health?.status || 'unknown'" />
        </div>
        <div class="small muted">{{ s.health?.message || '尚未检测' }}</div>

        <div v-if="hasAccountMeta(s.health?.extra)" class="vip-box mt-2">
          <div v-if="s.health.extra.nickname" class="small">
            账号：<strong>{{ s.health.extra.nickname }}</strong>
          </div>
          <div v-if="s.health.extra.vip_type" class="vip-tags mt-1">
            <span class="vip-badge" :class="s.health.extra.is_vip ? 'is-vip' : 'no-vip'">
              {{ s.health.extra.vip_type }}
              <template v-if="s.health.extra.vip_level"> · Lv.{{ s.health.extra.vip_level }}</template>
            </span>
            <span v-for="t in (s.health.extra.vip_tags || [])" :key="t" class="vip-badge sub-vip">
              {{ t }}
            </span>
          </div>
          <div v-if="s.health.extra.vip_expire_at" class="small muted mt-1">
            会员到期：{{ s.health.extra.vip_expire_at }}
          </div>
        </div>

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
      <div class="card-title"><span>近期账号告警记录</span></div>
      <div v-if="!expiredEvents.length" class="empty-state">暂无账号异常告警记录</div>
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
const healthCheckHours = ref(6)
const checking = ref(false)
const refreshingQq = ref(false)
const qrModal = reactive({ open: false, source: 'xima', loginType: 'qq' })

function hasAccountMeta(extra) {
  if (!extra || typeof extra !== 'object') return false
  return Boolean(extra.nickname || extra.vip_type || extra.vip_expire_at)
}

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
      api.get('/api/events?limit=50'),
    ])
    sources.value = sr.sources || []
    if (sr.health_check_hours !== undefined) healthCheckHours.value = Number(sr.health_check_hours)
    expiredEvents.value = (ev.events || []).filter((e) => String(e.event_type || '').startsWith('account.')).slice(0, 20)
    if (check) showToast('账号健康检测完成', 'ok')
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    checking.value = false
  }
}

async function checkNow() {
  checking.value = true
  try {
    const res = await api.post('/api/sources/check-health')
    await load(false)
    showToast(
      res.alerts_sent ? `检测完成，发现异常并已推送 ${res.alerts_sent} 条通知` : '全部账号健康检测完成',
      res.alerts_sent ? 'warn' : 'ok'
    )
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    checking.value = false
  }
}

async function saveHealthInterval() {
  try {
    await api.put('/api/settings', {
      settings: { account_health_check_hours: healthCheckHours.value },
    })
    showToast(
      healthCheckHours.value > 0
        ? `已开启每 ${healthCheckHours.value} 小时自动监测`
        : '已关闭账号健康自动监测',
      'ok'
    )
  } catch (e) {
    showToast(`保存失败：${e.message}`, 'err')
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

<style scoped>
.vip-box {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--bg-soft, rgba(148, 163, 184, 0.08));
  border: 1px solid var(--border, rgba(148, 163, 184, 0.16));
}
.vip-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.vip-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.4;
}
.vip-badge.is-vip {
  background: rgba(245, 158, 11, 0.18);
  color: #f59e0b;
  border: 1px solid rgba(245, 158, 11, 0.35);
}
.vip-badge.sub-vip {
  background: rgba(56, 189, 248, 0.15);
  color: #38bdf8;
  border: 1px solid rgba(56, 189, 248, 0.3);
}
.vip-badge.no-vip {
  background: rgba(148, 163, 184, 0.14);
  color: var(--text-muted, #94a3b8);
  border: 1px solid rgba(148, 163, 184, 0.25);
}
</style>

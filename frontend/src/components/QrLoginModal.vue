<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-panel narrow">
      <div class="modal-header">
        <strong>{{ title }}</strong>
        <button class="btn btn-sm" @click="emit('close')">关闭</button>
      </div>
      <div class="modal-body" style="text-align:center">
        <div v-if="loading" class="muted" style="padding:36px 0">正在生成二维码…</div>
        <div v-else-if="errorMsg" class="banner banner-err">{{ errorMsg }}</div>
        <template v-else>
          <img
            v-if="imageDataUrl"
            :src="imageDataUrl"
            alt="扫码登录二维码"
            style="width:220px;height:220px;border:1px solid var(--border);border-radius:10px;background:#fff;padding:8px"
          />
          <div class="mt-3" style="font-weight:600">{{ statusText }}</div>
          <div class="small muted mt-2" v-if="status !== 'confirmed' && status !== 'expired'">
            剩余有效时间：{{ remainText }}
          </div>
          <div class="small muted mt-2">
            {{ tipText }}
          </div>
        </template>
      </div>
      <div class="modal-footer">
        <button v-if="status === 'expired' || errorMsg" class="btn btn-primary" @click="startQr">重新获取</button>
        <button class="btn" @click="emit('close')">完成/关闭</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, showToast } from '../api/client'

const props = defineProps({
  source: { type: String, required: true }, // xima | qqvip
  loginType: { type: String, default: 'qq' }, // qq | wx (for qqvip)
})
const emit = defineEmits(['close', 'success'])

const loading = ref(true)
const errorMsg = ref('')
const qrId = ref('')
const imageDataUrl = ref('')
const status = ref('waiting')
const statusText = ref('等待扫码确认')
const remainingSec = ref(300)

let pollTimer = null
let countdownTimer = null
let polling = false

const title = computed(() => {
  if (props.source === 'xima') return '喜马拉雅扫码登录'
  return props.loginType === 'wx' ? 'QQ音乐（微信扫码）登录' : 'QQ音乐（QQ 扫码）登录'
})

const tipText = computed(() => {
  if (props.source === 'xima') return '请打开喜马拉雅 App → 扫一扫并确认登录'
  return props.loginType === 'wx'
    ? '请打开微信扫一扫并确认授权'
    : '请打开手机 QQ 扫一扫并确认授权'
})

const remainText = computed(() => {
  const m = Math.floor(remainingSec.value / 60)
  const s = remainingSec.value % 60
  return `${m}:${String(s).padStart(2, '0')}`
})

function clearTimers() {
  if (pollTimer) { window.clearInterval(pollTimer); pollTimer = null }
  if (countdownTimer) { window.clearInterval(countdownTimer); countdownTimer = null }
}

async function startQr() {
  clearTimers()
  loading.value = true
  errorMsg.value = ''
  status.value = 'waiting'
  statusText.value = '等待扫码确认'
  try {
    const endpoint = props.source === 'xima'
      ? '/api/sources/xima/qr'
      : `/api/sources/qqvip/qr?login_type=${props.loginType}`
    const data = await api.post(endpoint)
    qrId.value = data.qr_id
    imageDataUrl.value = data.image_data_url
    remainingSec.value = data.expires_in || 300
    loading.value = false

    countdownTimer = window.setInterval(() => {
      if (remainingSec.value > 0) remainingSec.value -= 1
      else {
        status.value = 'expired'
        statusText.value = '二维码已过期'
        clearTimers()
      }
    }, 1000)

    pollTimer = window.setInterval(pollOnce, 2000)
  } catch (e) {
    loading.value = false
    errorMsg.value = e.message || '生成二维码失败'
  }
}

async function pollOnce() {
  if (!qrId.value || polling || status.value === 'confirmed' || status.value === 'expired') return
  polling = true
  try {
    const path = props.source === 'xima'
      ? `/api/sources/xima/qr/${qrId.value}`
      : `/api/sources/qqvip/qr/${qrId.value}`
    const res = await api.get(path)
    if (status.value === 'confirmed') return
    status.value = res.status
    statusText.value = res.message || res.status
    if (res.status === 'confirmed') {
      clearTimers()
      const msg = res.health?.status === 'risk_limited'
        ? '扫码登录成功，凭据已保存（接口当前处于风控冷却中，无需重复扫码）'
        : '扫码登录成功，凭据已保存'
      showToast(msg, res.health?.status === 'risk_limited' ? 'warn' : 'ok')
      emit('success', res)
    } else if (res.status === 'expired' || res.status === 'error') {
      clearTimers()
    }
  } catch (e) {
    // keep polling transient glitches
  } finally {
    polling = false
  }
}

onMounted(startQr)
onBeforeUnmount(clearTimers)
</script>

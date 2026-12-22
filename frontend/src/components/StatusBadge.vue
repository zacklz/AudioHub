<template>
  <span class="badge" :class="cls">{{ label }}</span>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  status: { type: String, default: '' },
})

const MAP = {
  // Task statuses
  created: ['待启动', 'badge-muted'],
  probing: ['试水中', 'badge-info'],
  running: ['下载中', 'badge-brand'],
  reconciling: ['对账中', 'badge-info'],
  paused: ['已暂停', 'badge-warn'],
  done: ['已完成', 'badge-ok'],
  partial: ['部分完成', 'badge-warn'],
  failed: ['失败', 'badge-err'],
  cancelled: ['已取消', 'badge-muted'],
  // Account health
  ok: ['正常', 'badge-ok'],
  anonymous_ok: ['免登录可用', 'badge-ok'],
  expired: ['已失效', 'badge-err'],
  unconfigured: ['未登录', 'badge-warn'],
  risk_limited: ['风控冷却中', 'badge-warn'],
  unknown: ['未检测', 'badge-muted'],
  // Notification delivery
  sent: ['已送达', 'badge-ok'],
  skipped: ['未开启通道', 'badge-muted'],
  pending: ['发送中', 'badge-info'],
}

const label = computed(() => (MAP[props.status] ? MAP[props.status][0] : props.status || '未知'))
const cls = computed(() => (MAP[props.status] ? MAP[props.status][1] : 'badge-muted'))
</script>

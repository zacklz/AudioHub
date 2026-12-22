<template>
  <div class="modal-backdrop" @click.self="!busy && emit('cancel')">
    <div class="modal-panel narrow">
      <div class="modal-header">
        <div>
          <h3 style="margin:0;color:var(--warn)">开启「同平台同时多部下载」风险提示</h3>
        </div>
        <button class="btn btn-sm" :disabled="busy" @click="emit('cancel')">关闭</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px">
        <div class="small" style="line-height:1.6">
          为了保护您的平台账号，系统默认限制<strong>同一平台一次只下载 1 本有声书</strong>，其余任务会自动排队等待。
        </div>
        <div class="banner banner-warn" style="margin:0;line-height:1.65">
          <strong>开启多部同时下载后需要注意：</strong>
          <ul style="margin:6px 0 0 18px;padding:0">
            <li>同一平台将允许最多 <strong>{{ maxConcurrency }}</strong> 部作品并行下载。</li>
            <li>多任务同时拉取会成倍提升请求频率，<strong>显著增加触发风控、验证码、临时限流甚至账号异常的概率</strong>。</li>
            <li>建议仅在下载短篇或急需时临时开启，平时保持安全顺序下载。</li>
          </ul>
        </div>
      </div>
      <div class="modal-footer">
        <button class="btn" :disabled="busy" @click="emit('cancel')">保持安全逐本下载</button>
        <button class="btn btn-danger" :disabled="busy" @click="emit('confirm')">
          {{ busy ? '开启中…' : '我已知晓风险，确认开启' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
defineProps({
  maxConcurrency: { type: Number, default: 2 },
  busy: { type: Boolean, default: false },
})

const emit = defineEmits(['cancel', 'confirm'])
</script>

<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">关于 Audio Hub</h1>
        <p class="page-subtitle">版本信息、仓库地址与远程更新检查</p>
      </div>
    </div>

    <div class="grid-2">
      <!-- Version & Runtime Info -->
      <div class="card" style="margin-top:0">
        <div class="card-title">
          <div style="display:flex;align-items:center;gap:10px">
            <img src="/icons/audiohub-icon-rounded.svg" alt="Audio Hub" style="width:36px;height:36px;border-radius:8px" />
            <div>
              <div>{{ about.name || 'Audio Hub' }}</div>
              <div class="small muted" style="font-weight:400">{{ about.subtitle || '音频资源下载中心' }}</div>
            </div>
          </div>
          <span class="badge badge-brand">v{{ about.version || '0.3.0' }}</span>
        </div>

        <div class="kv-list">
          <div class="kv-row">
            <span class="muted">当前版本</span>
            <strong>v{{ about.version || '0.3.0' }}</strong>
          </div>
          <div class="kv-row">
            <span class="muted">构建提交</span>
            <code>{{ about.commit || '本地/未注入' }}</code>
          </div>
          <div class="kv-row" v-if="about.build_time">
            <span class="muted">构建时间</span>
            <span class="small">{{ about.build_time }}</span>
          </div>
          <div class="kv-row">
            <span class="muted">音频转码（ffmpeg）</span>
            <span class="badge" :class="about.ffmpeg_available ? 'badge-ok' : 'badge-warn'">
              {{ about.ffmpeg_available ? '已就绪' : '未检测到' }}
            </span>
          </div>
          <div class="kv-row">
            <span class="muted">支持来源</span>
            <span class="small">{{ (about.sources || []).map((s) => sourceLabel(s)).join(' · ') || '喜马拉雅 · QQ音乐 · 酷我音乐' }}</span>
          </div>
        </div>
      </div>

      <!-- Repo & Container Image -->
      <div class="card" style="margin-top:0">
        <div class="card-title"><span>项目地址与镜像</span></div>
        <div class="kv-list">
          <div class="kv-row">
            <span class="muted">GitHub 仓库</span>
            <a :href="about.repo_url || 'https://github.com/zacklz/AudioHub'" target="_blank" rel="noopener">
              {{ about.repo_url || 'https://github.com/zacklz/AudioHub' }}
            </a>
          </div>
          <div class="kv-row">
            <span class="muted">Releases 页面</span>
            <a :href="about.releases_url || 'https://github.com/zacklz/AudioHub/releases'" target="_blank" rel="noopener">
              查看发行版与更新记录 ↗
            </a>
          </div>
          <div class="kv-row">
            <span class="muted">容器镜像</span>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <code>{{ about.image || 'ghcr.io/zacklz/audiohub:latest' }}</code>
              <button class="btn btn-sm" @click="copyText(about.image || 'ghcr.io/zacklz/audiohub:latest')">复制</button>
            </div>
          </div>
          <div class="kv-row">
            <span class="muted">更新命令</span>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <code>{{ about.update_command || 'docker compose pull && docker compose up -d' }}</code>
              <button class="btn btn-sm" @click="copyText(about.update_command || 'docker compose pull && docker compose up -d')">复制</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Update Check Result -->
    <div class="card mt-4">
      <div class="card-title">
        <span>远程更新状态</span>
        <div style="display:flex;align-items:center;gap:8px">
          <span v-if="updateInfo" class="badge" :class="updateBadgeClass">{{ updateBadgeText }}</span>
          <button v-if="updateInfo" class="btn btn-sm" :disabled="checking" @click="checkUpdate">
            {{ checking ? '检查中…' : '重新检查' }}
          </button>
        </div>
      </div>

      <div v-if="!updateInfo" class="empty-state">
        <button class="btn btn-primary" :disabled="checking" @click="checkUpdate">
          {{ checking ? '检查中…' : '检查更新' }}
        </button>
      </div>

      <template v-else>
        <div v-if="updateInfo.check_error" class="banner banner-err">{{ updateInfo.check_error }}</div>
        <div v-else class="kv-list">
          <div class="kv-row" v-if="updateInfo.latest_version">
            <span class="muted">最新发行版 / Tag</span>
            <div>
              <strong>v{{ updateInfo.latest_version }}</strong>
              <a v-if="updateInfo.release_url" :href="updateInfo.release_url" target="_blank" rel="noopener" class="small" style="margin-left:8px">
                前往查看 ↗
              </a>
            </div>
          </div>
          <div class="kv-row" v-if="updateInfo.latest_commit">
            <span class="muted">main 分支最新提交</span>
            <div>
              <code>{{ updateInfo.latest_commit }}</code>
              <span class="small muted" style="margin-left:8px">{{ updateInfo.latest_commit_message }}</span>
            </div>
          </div>
          <div class="kv-row">
            <span class="muted">检查时间</span>
            <span class="small muted">{{ updateInfo.checked_at }}</span>
          </div>
        </div>

        <pre v-if="updateInfo.release_notes" class="release-notes mt-3">{{ updateInfo.release_notes }}</pre>
      </template>

      <div class="field-hint mt-3">
        {{ about.update_note || '本应用仅支持检查新版本；更新镜像请执行 docker compose pull && docker compose up -d。' }}
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api, showToast, sourceLabel } from '../api/client'

const checking = ref(false)
const about = reactive({
  name: 'Audio Hub',
  subtitle: '音频资源下载中心',
  version: '0.3.0',
  commit: '',
  build_time: '',
  repo_url: 'https://github.com/zacklz/AudioHub',
  releases_url: 'https://github.com/zacklz/AudioHub/releases',
  image: 'ghcr.io/zacklz/audiohub:latest',
  ffmpeg_available: false,
  sources: [],
  update_command: 'docker compose pull && docker compose up -d',
  update_note: '',
})
const updateInfo = ref(null)

const updateBadgeText = computed(() => {
  if (!updateInfo.value) return ''
  if (updateInfo.value.check_error) return '检查失败'
  if (updateInfo.value.has_release_update) return `发现新版本 v${updateInfo.value.latest_version}`
  if (updateInfo.value.has_commit_update) return `main 有新提交 (${updateInfo.value.latest_commit})`
  return '已是最新'
})

const updateBadgeClass = computed(() => {
  if (!updateInfo.value) return 'badge-muted'
  if (updateInfo.value.check_error) return 'badge-err'
  if (updateInfo.value.update_available) return 'badge-warn'
  return 'badge-ok'
})

async function loadAbout() {
  try {
    const res = await api.get('/api/system/about')
    Object.assign(about, res || {})
  } catch (e) {
    showToast(`读取关于信息失败：${e.message}`, 'err')
  }
}

async function checkUpdate() {
  checking.value = true
  try {
    const res = await api.get('/api/system/check-update')
    updateInfo.value = res
    if (res.check_error) {
      showToast(res.check_error, 'warn')
    } else if (res.has_release_update) {
      showToast(`发现新版本 v${res.latest_version}`, 'warn')
    } else if (res.has_commit_update) {
      showToast(`main 分支已有新提交 ${res.latest_commit}`, 'info')
    } else {
      showToast('当前已是最新版本', 'ok')
    }
  } catch (e) {
    showToast(`检查更新失败：${e.message}`, 'err')
  } finally {
    checking.value = false
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
    showToast('已复制到剪贴板', 'ok')
  } catch {
    showToast('复制失败，请手动选中复制', 'warn')
  }
}

onMounted(loadAbout)
</script>

<style scoped>
.kv-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.kv-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
}
.kv-row:last-child {
  border-bottom: 0;
  padding-bottom: 0;
}
.release-notes {
  background: var(--bg-subtle);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 0;
}
</style>

<template>
  <div v-if="isPublic">
    <router-view />
  </div>
  <div v-else class="app-shell">
    <!-- Desktop Sidebar -->
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-mark"><img src="/icons/audiohub-icon-rounded.svg" alt="Audio Hub" /></div>
        <div>
          <div class="brand-title">Audio Hub</div>
          <div class="brand-sub">音频资源下载中心</div>
        </div>
      </div>

      <router-link to="/" class="nav-link" exact>仪表盘</router-link>
      <router-link to="/search" class="nav-link">搜索资源</router-link>
      <router-link to="/tasks" class="nav-link" style="justify-content:space-between">
        <span>下载任务</span>
        <span v-if="activeTaskCount > 0" class="nav-badge">{{ activeTaskCount > 99 ? '99+' : activeTaskCount }}</span>
      </router-link>
      <router-link to="/accounts" class="nav-link">账号健康</router-link>
      <router-link to="/downloads" class="nav-link">下载暂存</router-link>
      <router-link to="/subscriptions" class="nav-link">书库与续更</router-link>
      <router-link to="/scraper" class="nav-link">本地刮削整理</router-link>
      <router-link to="/events" class="nav-link">事件日志</router-link>
      <router-link to="/settings" class="nav-link">系统设置</router-link>

      <div class="sidebar-footer">
        <div class="sidebar-footer-row">
          <router-link to="/about" class="nav-link" style="flex:1;margin-bottom:0">关于</router-link>
          <button
            type="button"
            class="theme-icon-btn"
            :title="theme === 'dark' ? '切换白天模式' : '切换夜间模式'"
            :aria-label="theme === 'dark' ? '切换白天模式' : '切换夜间模式'"
            @click="toggleTheme"
          >
            <svg v-if="theme === 'dark'" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
            </svg>
            <svg v-else viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
            </svg>
          </button>
        </div>
        <button class="nav-link" style="width:100%;border:0;background:none;cursor:pointer;text-align:left;margin-top:4px" @click="doLogout">
          退出登录
        </button>
      </div>
    </aside>

    <div class="main-area">
      <!-- Mobile Topbar -->
      <header class="mobile-topbar">
        <div style="display:flex;align-items:center;gap:8px">
          <span class="brand-mark" style="width:28px;height:28px;border-radius:7px"><img src="/icons/audiohub-icon-rounded.svg" alt="Audio Hub" /></span>
          <strong>{{ route.meta.title || 'Audio Hub' }}</strong>
        </div>
        <div style="display:flex;gap:10px;align-items:center">
          <button
            type="button"
            class="theme-icon-btn mobile"
            :title="theme === 'dark' ? '切换白天模式' : '切换夜间模式'"
            :aria-label="theme === 'dark' ? '切换白天模式' : '切换夜间模式'"
            @click="toggleTheme"
          >
            <svg v-if="theme === 'dark'" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
            </svg>
            <svg v-else viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
            </svg>
          </button>
          <router-link to="/downloads" class="small" style="color:#d0d5dd">暂存</router-link>
          <router-link to="/subscriptions" class="small" style="color:#d0d5dd">续更</router-link>
          <router-link to="/scraper" class="small" style="color:#d0d5dd">刮削</router-link>
          <router-link to="/events" class="small" style="color:#d0d5dd">日志</router-link>
          <router-link to="/settings" class="small" style="color:#d0d5dd">设置</router-link>
          <router-link to="/about" class="small" style="color:#d0d5dd">关于</router-link>
        </div>
      </header>

      <main class="page-content">
        <router-view />
      </main>
    </div>

    <!-- Mobile Bottom Navigation -->
    <nav class="bottom-nav">
      <router-link to="/" exact><span>首页</span></router-link>
      <router-link to="/search"><span>搜索</span></router-link>
      <router-link to="/tasks">
        <span>任务</span>
        <span v-if="activeTaskCount > 0" class="bottom-badge">{{ activeTaskCount > 99 ? '99+' : activeTaskCount }}</span>
      </router-link>
      <router-link to="/accounts"><span>账号</span></router-link>
      <router-link to="/settings"><span>设置</span></router-link>
    </nav>
  </div>

  <!-- Toast Stack -->
  <div class="toast-container">
    <div v-for="t in toastState.items" :key="t.id" class="toast" :class="t.type">
      {{ t.message }}
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, showToast, toastState } from './api/client'
import { setAuthed } from './router'

const route = useRoute()
const router = useRouter()
const isPublic = computed(() => Boolean(route.meta.public))
const theme = ref(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light')
const activeTaskCount = ref(0)
let badgeTimer = null

function applyTheme(next) {
  theme.value = next
  document.documentElement.dataset.theme = next
  localStorage.setItem('audiohub_theme', next)
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) meta.setAttribute('content', next === 'dark' ? '#0f1318' : '#181c22')
}

function toggleTheme() {
  applyTheme(theme.value === 'dark' ? 'light' : 'dark')
}

async function refreshActiveBadge() {
  if (isPublic.value) {
    activeTaskCount.value = 0
    return
  }
  try {
    const res = await api.get('/api/health')
    activeTaskCount.value = Number(res?.active_tasks || 0)
  } catch {
    // ignore transient poll failure
  }
}

watch(() => route.fullPath, () => {
  refreshActiveBadge()
})

onMounted(() => {
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light')
  refreshActiveBadge()
  window.addEventListener('audiohub:tasks-changed', refreshActiveBadge)
  badgeTimer = window.setInterval(refreshActiveBadge, 4000)
})

onBeforeUnmount(() => {
  window.removeEventListener('audiohub:tasks-changed', refreshActiveBadge)
  if (badgeTimer) window.clearInterval(badgeTimer)
})

async function doLogout() {
  try {
    await api.post('/api/auth/logout')
  } catch {
    // ignore
  }
  setAuthed(false)
  showToast('已退出登录', 'info')
  router.push('/login')
}
</script>

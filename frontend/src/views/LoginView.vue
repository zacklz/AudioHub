<template>
  <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px;background:var(--bg)">
    <div class="card" style="width:100%;max-width:400px;padding:28px 24px">
      <div style="display:flex;align-items:center;gap:12px;margin-bottom:20px">
        <div class="brand-mark" style="width:44px;height:44px;border-radius:11px"><img src="/icons/audiohub-icon-rounded.svg" alt="Audio Hub" /></div>
        <div>
          <h1 style="margin:0;font-size:20px">Audio Hub</h1>
          <div class="small muted">音频资源下载中心（局域网管理员账号）</div>
        </div>
      </div>

      <div v-if="error" class="banner banner-err">{{ error }}</div>

      <div v-if="checking" class="empty-state" style="padding:20px">正在检查初始化状态…</div>

      <!-- First-time account setup -->
      <form v-else-if="needsSetup" @submit.prevent="submitSetup">
        <div class="banner banner-info">
          首次启动，请创建您的管理员账号与密码（至少 6 位）。
        </div>
        <div class="field mb-2">
          <label for="setup-user">管理员账号</label>
          <input
            id="setup-user"
            v-model="username"
            type="text"
            class="input"
            placeholder="例如：zack 或 admin"
            minlength="2"
            maxlength="32"
            autocomplete="username"
            required
          />
        </div>
        <div class="field mb-2">
          <label for="setup-pw">登录密码</label>
          <input
            id="setup-pw"
            v-model="password"
            type="password"
            class="input"
            placeholder="请输入至少 6 位密码"
            minlength="6"
            autocomplete="new-password"
            required
          />
        </div>
        <div class="field mb-3">
          <label for="setup-pw2">确认密码</label>
          <input
            id="setup-pw2"
            v-model="confirmPassword"
            type="password"
            class="input"
            placeholder="再次输入密码"
            minlength="6"
            autocomplete="new-password"
            required
          />
        </div>
        <button type="submit" class="btn btn-primary" style="width:100%;min-height:42px" :disabled="loading">
          {{ loading ? '创建中…' : '创建账号并进入控制台' }}
        </button>
      </form>

      <!-- Regular login -->
      <form v-else @submit.prevent="submitLogin">
        <div class="field mb-2">
          <label for="login-user">账号</label>
          <input
            id="login-user"
            v-model="username"
            type="text"
            class="input"
            placeholder="请输入管理员账号"
            autocomplete="username"
            required
          />
        </div>
        <div class="field mb-3">
          <label for="pw">密码</label>
          <input
            id="pw"
            v-model="password"
            type="password"
            class="input"
            placeholder="请输入登录密码"
            autocomplete="current-password"
            autofocus
            required
          />
        </div>
        <button type="submit" class="btn btn-primary" style="width:100%;min-height:42px" :disabled="loading">
          {{ loading ? '登录中…' : '登录控制台' }}
        </button>
      </form>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, showToast } from '../api/client'
import { setAuthed } from '../router'

const router = useRouter()
const route = useRoute()
const checking = ref(true)
const needsSetup = ref(false)
const username = ref('admin')
const password = ref('')
const confirmPassword = ref('')
const loading = ref(false)
const error = ref('')

function navigateNext() {
  const target = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/')
    ? route.query.redirect
    : '/'
  router.replace(target)
}

async function checkStatus() {
  checking.value = true
  try {
    const st = await api.get('/api/auth/status')
    needsSetup.value = Boolean(st.needs_setup)
    if (st.username_hint) username.value = st.username_hint
  } catch {
    needsSetup.value = false
  } finally {
    checking.value = false
  }
}

async function submitSetup() {
  error.value = ''
  if (password.value !== confirmPassword.value) {
    error.value = '两次输入的密码不一致'
    return
  }
  loading.value = true
  try {
    await api.post('/api/auth/setup', {
      username: username.value.trim(),
      password: password.value,
    })
    setAuthed(true)
    showToast('管理员账号已创建', 'ok')
    navigateNext()
  } catch (e) {
    error.value = e.message || '初始化失败'
  } finally {
    loading.value = false
  }
}

async function submitLogin() {
  loading.value = true
  error.value = ''
  try {
    await api.post('/api/auth/login', {
      username: username.value.trim(),
      password: password.value,
    })
    setAuthed(true)
    showToast('欢迎回来', 'ok')
    navigateNext()
  } catch (e) {
    error.value = e.message || '登录失败'
  } finally {
    loading.value = false
  }
}

onMounted(checkStatus)
</script>

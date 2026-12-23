import { reactive } from 'vue'

let routerRef = null
export function bindRouter(r) {
  routerRef = r
}

export const toastState = reactive({
  items: [],
})

let toastSeq = 0
export function showToast(message, type = 'info', duration = 3200) {
  const id = ++toastSeq
  toastState.items.push({ id, message, type })
  window.setTimeout(() => {
    const idx = toastState.items.findIndex((i) => i.id === id)
    if (idx !== -1) toastState.items.splice(idx, 1)
  }, duration)
}

export class ApiError extends Error {
  constructor(message, status, data = null) {
    super(message)
    this.status = status
    this.data = data
  }
}

export async function apiRequest(path, options = {}) {
  const opts = {
    credentials: 'include',
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(options.headers || {}),
    },
    ...options,
  }
  if (opts.body && typeof opts.body !== 'string') {
    opts.body = JSON.stringify(opts.body)
  }
  const resp = await fetch(path, opts)
  const contentType = resp.headers.get('content-type') || ''
  const data = contentType.includes('application/json') ? await resp.json() : await resp.text()
  if (!resp.ok) {
    if (resp.status === 401 && path !== '/api/auth/login' && path !== '/api/auth/me' && path !== '/api/auth/credentials') {
      if (routerRef && routerRef.currentRoute.value.path !== '/login') {
        routerRef.push({ path: '/login', query: { redirect: routerRef.currentRoute.value.fullPath } })
      }
    }
    const detail = (data && typeof data === 'object' && (data.detail || data.message)) || `请求失败 (${resp.status})`
    throw new ApiError(detail, resp.status, data)
  }
  return data
}

export const api = {
  get: (p) => apiRequest(p, { method: 'GET' }),
  post: (p, body) => apiRequest(p, { method: 'POST', body }),
  put: (p, body) => apiRequest(p, { method: 'PUT', body }),
  patch: (p, body) => apiRequest(p, { method: 'PATCH', body }),
  del: (p) => apiRequest(p, { method: 'DELETE' }),
}

export function formatPlayCount(val, source) {
  if (val === null || val === undefined || val === '') {
    return source === 'qqvip' ? '无数据' : '-'
  }
  const n = Number(val)
  if (!Number.isFinite(n)) return '-'
  if (n >= 1e8) return `${(n / 1e8).toFixed(2)}亿`
  if (n >= 1e4) return `${(n / 1e4).toFixed(1)}万`
  return String(Math.round(n))
}

export function formatDuration(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return '-'
  const s = Math.max(0, Math.round(Number(sec)))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const rem = s % 60
  if (h > 0) return `${h}时${String(m).padStart(2, '0')}分`
  return `${m}分${String(rem).padStart(2, '0')}秒`
}

export function formatBytes(bytes) {
  const n = Number(bytes || 0)
  if (!n) return '0B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = n
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v.toFixed(i === 0 ? 0 : 1)}${units[i]}`
}

export function sourceLabel(src) {
  return ({ xima: '喜马拉雅', qqvip: 'QQ音乐', kw: '酷我' })[src] || src
}

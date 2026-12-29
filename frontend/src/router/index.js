import { createRouter, createWebHistory } from 'vue-router'
import { api, bindRouter } from '../api/client'

import LoginView from '../views/LoginView.vue'
import DashboardView from '../views/DashboardView.vue'
import SearchView from '../views/SearchView.vue'
import TasksView from '../views/TasksView.vue'
import TaskDetailView from '../views/TaskDetailView.vue'
import AccountsView from '../views/AccountsView.vue'
import StagingView from '../views/StagingView.vue'
import SubscriptionsView from '../views/SubscriptionsView.vue'
import ScraperView from '../views/ScraperView.vue'
import EventsView from '../views/EventsView.vue'
import SettingsView from '../views/SettingsView.vue'
import AboutView from '../views/AboutView.vue'

const routes = [
  { path: '/login', name: 'login', component: LoginView, meta: { public: true, title: '登录' } },
  { path: '/', name: 'dashboard', component: DashboardView, meta: { title: '仪表盘' } },
  { path: '/search', name: 'search', component: SearchView, meta: { title: '搜索资源' } },
  { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '下载任务' } },
  { path: '/tasks/:id', name: 'task-detail', component: TaskDetailView, meta: { title: '任务详情' } },
  { path: '/accounts', name: 'accounts', component: AccountsView, meta: { title: '账号健康' } },
  { path: '/staging', name: 'staging', component: StagingView, meta: { title: '已下载' } },
  { path: '/downloads', name: 'downloads', component: StagingView, meta: { title: '已下载' } },
  { path: '/subscriptions', name: 'subscriptions', component: SubscriptionsView, meta: { title: '书库与续更' } },
  { path: '/scraper', name: 'scraper', component: ScraperView, meta: { title: '本地刮削整理' } },
  { path: '/events', name: 'events', component: EventsView, meta: { title: '事件日志' } },
  { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '系统设置' } },
  { path: '/about', name: 'about', component: AboutView, meta: { title: '关于' } },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

let authChecked = false
let isAuthed = false

export function setAuthed(val) {
  authChecked = true
  isAuthed = val
}

router.beforeEach(async (to) => {
  if (to.meta.public) return true
  if (!authChecked) {
    try {
      await api.get('/api/auth/me')
      isAuthed = true
    } catch {
      isAuthed = false
    }
    authChecked = true
  }
  if (!isAuthed) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  return true
})

bindRouter(router)
export default router

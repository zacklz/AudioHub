<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">下载暂存</h1>
        <p class="page-subtitle">下载中及待入库的暂存目录 · 已入库书籍请在「书库与续更」查看</p>
      </div>
      <div class="btn-row">
        <router-link to="/subscriptions" class="btn">查看正式书库</router-link>
        <button class="btn" @click="load">刷新</button>
      </div>
    </div>

    <div class="banner banner-info" v-if="disk">
      暂存目录路径：<code>{{ root }}</code> · 当前磁盘可用 <strong>{{ disk.free_gb }} GB</strong>
    </div>

    <!-- Batch delete toolbar -->
    <div v-if="selectedNames.length" class="card mb-3" style="padding:10px 14px">
      <div class="btn-row" style="justify-content:space-between">
        <div class="btn-row">
          <strong class="small">已选择 {{ selectedNames.length }} 个目录</strong>
          <button class="btn btn-sm" @click="selectedNames = []">取消选择</button>
        </div>
        <div class="btn-row">
          <button class="btn btn-sm btn-primary" :disabled="organizing || deleting" @click="organizeBatch">
            {{ organizing ? '整理中…' : `整理命名与元数据（${selectedNames.length}）` }}
          </button>
          <button class="btn btn-sm btn-danger" :disabled="deleting || organizing" @click="deleteBatch">
            {{ deleting ? '删除中…' : `删除本地文件（${selectedNames.length}）` }}
          </button>
        </div>
      </div>
    </div>

    <div class="card">
      <div v-if="!items.length" class="empty-state">
        <div>当前暂存目录为空（已入库书籍已移至正式书库）</div>
        <div class="mt-3">
          <router-link to="/subscriptions" class="btn btn-sm btn-primary">前往书库与续更</router-link>
        </div>
      </div>

      <!-- Desktop Table -->
      <div v-else class="desktop-table table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:40px">
                <input type="checkbox" :checked="allSelected" @change="toggleAll" />
              </th>
              <th>目录名</th>
              <th>来源</th>
              <th>完成集数</th>
              <th>体积</th>
              <th>清单</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="it in items" :key="it.path">
              <td>
                <input type="checkbox" :checked="selectedSet.has(it.name)" @change="toggleOne(it.name)" />
              </td>
              <td><strong>{{ it.name }}</strong></td>
              <td>{{ it.source ? sourceLabel(it.source) : '-' }}</td>
              <td>{{ it.done }} / {{ it.total }}</td>
              <td class="small">{{ formatBytes(it.size_bytes) }}</td>
              <td>
                <span class="badge" :class="it.has_manifest ? 'badge-ok' : 'badge-warn'">
                  {{ it.has_manifest ? '已带清单' : '无清单' }}
                </span>
              </td>
              <td style="white-space:nowrap">
                <div class="btn-row" style="flex-wrap:nowrap;gap:6px">
                  <button
                    class="btn btn-sm btn-primary"
                    :disabled="organizing || deleting || finalizing"
                    @click="finalizeOne(it)"
                  >一键入库</button>
                  <button
                    v-if="it.has_manifest"
                    class="btn btn-sm"
                    :disabled="organizing || deleting || finalizing"
                    @click="organizeOne(it)"
                  >整理命名/元数据</button>
                  <button class="btn btn-sm btn-danger-outline" :disabled="deleting || organizing || finalizing" @click="deleteOne(it)">
                    删除文件
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Mobile Cards -->
      <div v-if="items.length" class="mobile-cards">
        <div class="btn-row mb-2">
          <label class="checkbox-row small">
            <input type="checkbox" :checked="allSelected" @change="toggleAll" />
            全选（{{ items.length }}）
          </label>
        </div>
        <div
          v-for="it in items"
          :key="'m-' + it.path"
          style="border:1px solid var(--border);border-radius:10px;padding:12px"
        >
          <label class="checkbox-row" style="align-items:flex-start">
            <input type="checkbox" :checked="selectedSet.has(it.name)" @change="toggleOne(it.name)" style="margin-top:3px" />
            <div style="flex:1;min-width:0">
              <strong style="word-break:break-word">{{ it.name }}</strong>
              <div class="small muted mt-2" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
                <span v-if="it.source" class="badge badge-info">{{ sourceLabel(it.source) }}</span>
                <span>{{ it.done }} / {{ it.total }} 集</span>
                <span>{{ formatBytes(it.size_bytes) }}</span>
              </div>
            </div>
          </label>
          <div class="btn-row mt-2" style="justify-content:flex-end">
            <button
              class="btn btn-sm btn-primary"
              :disabled="organizing || deleting || finalizing"
              @click="finalizeOne(it)"
            >一键入库</button>
            <button
              v-if="it.has_manifest"
              class="btn btn-sm"
              :disabled="organizing || deleting || finalizing"
              @click="organizeOne(it)"
            >整理命名/元数据</button>
            <button class="btn btn-sm btn-danger-outline" :disabled="deleting || organizing || finalizing" @click="deleteOne(it)">
              删除本地文件
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, formatBytes, showToast, sourceLabel } from '../api/client'

const items = ref([])
const disk = ref(null)
const root = ref('')
const selectedNames = ref([])
const deleting = ref(false)
const organizing = ref(false)
const finalizing = ref(false)

const selectedSet = computed(() => new Set(selectedNames.value))
const allSelected = computed(() => items.value.length > 0 && selectedNames.value.length === items.value.length)

function toggleAll() {
  if (allSelected.value) selectedNames.value = []
  else selectedNames.value = items.value.map((i) => i.name)
}

function toggleOne(name) {
  const idx = selectedNames.value.indexOf(name)
  if (idx >= 0) selectedNames.value.splice(idx, 1)
  else selectedNames.value.push(name)
}

async function load() {
  try {
    const res = await api.get('/api/downloads')
    items.value = res.items || []
    disk.value = res.disk || null
    root.value = res.staging_root || ''
    const valid = new Set(items.value.map((i) => i.name))
    selectedNames.value = selectedNames.value.filter((n) => valid.has(n))
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function deleteOne(it) {
  if (!window.confirm(`确定彻底删除本地目录「${it.name}」及其全部音频文件（${formatBytes(it.size_bytes)}）吗？此操作不可恢复。`)) return
  deleting.value = true
  try {
    await api.post('/api/downloads/delete', { names: [it.name] })
    showToast(`已删除「${it.name}」`, 'ok')
    await load()
  } catch (e) {
    showToast(`删除失败：${e.message}`, 'err')
  } finally {
    deleting.value = false
  }
}

async function deleteBatch() {
  if (!selectedNames.value.length) return
  if (!window.confirm(`确定彻底删除选中的 ${selectedNames.value.length} 个本地目录及全部音频文件吗？此操作不可恢复。`)) return
  deleting.value = true
  try {
    const res = await api.post('/api/downloads/delete', { names: selectedNames.value })
    selectedNames.value = []
    showToast(`已删除 ${res.count} 个目录`, 'ok')
    await load()
  } catch (e) {
    showToast(`批量删除失败：${e.message}`, 'err')
  } finally {
    deleting.value = false
  }
}

async function finalizeOne(it) {
  if (!window.confirm(`确定将「${it.name}」移入正式听书库并登记书目吗？（同卷原子移动，不会重新下载）`)) return
  finalizing.value = true
  try {
    const res = await api.post(`/api/downloads/${encodeURIComponent(it.name)}/finalize`)
    showToast(`已入库至：${res.library_dir}`, 'ok')
    await load()
  } catch (e) {
    showToast(`入库失败：${e.message}`, 'err')
  } finally {
    finalizing.value = false
  }
}

async function organizeOne(it) {
  if (!window.confirm(`按当前命名与元数据配置整理「${it.name}」并补齐封面/简介/音轨标签吗？（不会重新下载音频；若有正在进行的任务请先暂停）`)) return
  organizing.value = true
  try {
    const res = await api.post('/api/downloads/organize', { names: [it.name], embed_tags: true })
    const r = (res.results || [])[0] || {}
    showToast(`整理完成：重命名 ${r.renamed_files || 0} 集，写入标签 ${r.tagged_files || 0} 集`, 'ok')
    await load()
  } catch (e) {
    showToast(`整理失败：${e.message}`, 'err')
  } finally {
    organizing.value = false
  }
}

async function organizeBatch() {
  if (!selectedNames.value.length) return
  if (!window.confirm(`按当前命名与元数据配置批量整理选中的 ${selectedNames.value.length} 个目录并补齐元数据吗？`)) return
  organizing.value = true
  try {
    const res = await api.post('/api/downloads/organize', { names: selectedNames.value, embed_tags: true })
    selectedNames.value = []
    showToast(`已整理 ${res.count || 0} 个目录`, 'ok')
    await load()
  } catch (e) {
    showToast(`批量整理失败：${e.message}`, 'err')
  } finally {
    organizing.value = false
  }
}

onMounted(load)
</script>

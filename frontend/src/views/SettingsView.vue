<template>
  <div>
    <div class="page-header">
      <div>
        <h1 class="page-title">系统设置</h1>
        <p class="page-subtitle">密钥类字段留空表示保持原值不修改；所有凭据均以 0600 权限保存</p>
      </div>
      <button class="btn btn-primary" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存设置' }}
      </button>
    </div>

    <!-- Base & Risk -->
    <div class="card">
      <div class="card-title"><span>基础与防风控默认项</span></div>
      <div class="form-grid">
        <div class="field">
          <label>同时下载任务数上限（1~3 本）</label>
          <input v-model.number="settings.global_max_concurrency" type="number" min="1" max="3" class="input" />
          <div class="field-hint">不同平台间默认可并行；同平台默认逐本排队，除非开启下方开关</div>
        </div>
        <div class="field">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px">
            <label style="margin:0">QQ音乐每日下载配额上限</label>
            <strong class="small" style="color:var(--brand)">{{ settings.qq_daily_limit }} 集/日</strong>
          </div>
          <div style="display:flex;align-items:center;gap:10px">
            <input
              v-model.number="settings.qq_daily_limit"
              type="range"
              min="500"
              max="3000"
              step="50"
              class="range-input"
            />
            <input
              v-model.number="settings.qq_daily_limit"
              type="number"
              min="500"
              max="3000"
              step="50"
              class="input"
              style="width:92px;flex-shrink:0"
              @blur="clampQqDailyLimit"
            />
          </div>
          <div class="field-hint" style="display:flex;justify-content:space-between">
            <span>500</span>
            <span>默认 1500（保存后同步生效于未完成任务）</span>
            <span>3000</span>
          </div>
        </div>
        <div class="field">
          <label>试水短集判定阈值（秒）</label>
          <input v-model.number="settings.trial_min_duration_sec" type="number" min="30" max="600" class="input" />
        </div>
        <div class="field">
          <label>自适应转码码率上限（kbps）</label>
          <input v-model.number="settings.transcode_max_kbps" type="number" min="64" max="320" class="input" />
        </div>
        <div class="field">
          <label>默认防风控限速档</label>
          <select v-model="settings.default_risk_profile" class="select">
            <option value="conservative">稳健（喜马VIP长篇推荐）</option>
            <option value="standard">标准（均衡加速）</option>
            <option value="fast">极速（多路并发，适合非VIP/免费书）</option>
          </select>
        </div>
        <div class="field">
          <label>磁盘低空间告警阈值（GB）</label>
          <input v-model.number="settings.disk_low_space_gb" type="number" min="10" class="input" />
        </div>
        <div class="field">
          <label>连载续更每日检查时间（10~23 时）</label>
          <input v-model.number="settings.subscription_check_hour" type="number" min="10" max="23" class="input" />
          <div class="field-hint">默认每天 10:15 检查全部已订阅连载</div>
        </div>
        <div class="field">
          <label>账号健康自动监测周期</label>
          <select v-model.number="settings.account_health_check_hours" class="select">
            <option :value="0">关闭</option>
            <option :value="1">每 1 小时</option>
            <option :value="3">每 3 小时</option>
            <option :value="6">每 6 小时（默认）</option>
            <option :value="12">每 12 小时</option>
            <option :value="24">每 24 小时</option>
          </select>
          <div class="field-hint">检测到失效或异常时自动走推送通知（12h 内同源不重复刷屏）</div>
        </div>
      </div>
      <div class="mt-3" style="display:flex;flex-direction:column;gap:8px">
        <label class="checkbox-row">
          <input
            type="checkbox"
            :checked="settings.allow_same_source_concurrency"
            @change="onToggleSameSource"
          />
          允许同一平台同时下载多部有声书（默认关闭，关闭时同平台排队逐本下载以防风控）
        </label>
        <label class="checkbox-row">
          <input type="checkbox" v-model="settings.auto_finalize" />
          下载完成后自动整理入成品库（默认关闭，保留在下载目录人工核对）
        </label>
      </div>
    </div>

    <!-- Naming & Metadata (Zero-scrape import) -->
    <div class="card">
      <div class="card-title">
        <span>命名规则与元数据（入库免刮削）</span>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>书目文件夹风格</label>
          <select v-model="folderPreset" class="select" @change="applyFolderPreset">
            <option v-for="p in FOLDER_PRESETS" :key="p.value" :value="p.value">{{ p.label }}</option>
            <option value="__custom__">自定义模板</option>
          </select>
          <input
            v-if="folderPreset === '__custom__'"
            v-model="settings.folder_template"
            class="input mt-2"
            placeholder="支持 {title} {narrator} {source} {album_id}"
          />
        </div>
        <div class="field">
          <label>单集文件名风格</label>
          <select v-model="namingPreset" class="select" @change="applyNamingPreset">
            <option v-for="p in NAMING_PRESETS" :key="p.value" :value="p.value">{{ p.label }}</option>
            <option value="__custom__">自定义模板</option>
          </select>
          <input
            v-if="namingPreset === '__custom__'"
            v-model="settings.naming_template"
            class="input mt-2"
            placeholder="支持 {index:04d} {title} {album} {narrator}"
          />
        </div>
      </div>
      <div class="banner banner-info mt-3" style="margin-bottom:10px">
        <div class="small"><strong>命名效果预览：</strong><code>{{ namingPreview }}</code></div>
      </div>
      <div style="display:flex;flex-direction:column;gap:8px">
        <label class="checkbox-row">
          <input type="checkbox" v-model="settings.auto_clean_names" />
          自动清洗书名营销后缀、单集重复书名及广告括号尾巴（如「请订阅、好评」）
        </label>
        <label class="checkbox-row">
          <input type="checkbox" v-model="settings.write_book_metadata" />
          下载时自动生成书籍元数据文件（cover.jpg、description.txt、metadata.json，供 ABS / 道理鱼直接读取）
        </label>
        <label class="checkbox-row">
          <input type="checkbox" v-model="settings.embed_audio_metadata" />
          下载时自动内嵌音轨 ID3/MP4 标签与封面图（title / album / artist / track + 封面，使用 ffmpeg 零重编码）
        </label>
      </div>
    </div>

    <ConcurrencyWarningModal
      v-if="showConcurrencyWarn"
      :max-concurrency="settings.global_max_concurrency || 2"
      @cancel="showConcurrencyWarn = false"
      @confirm="confirmSameSource"
    />

    <!-- Account Credentials -->
    <div class="card">
      <div class="card-title">
        <span>控制台账号管理</span>
        <button class="btn btn-sm btn-primary" :disabled="savingCreds" @click="updateCredentials">
          {{ savingCreds ? '修改中…' : '更新账密' }}
        </button>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>当前登录账号</label>
          <input :value="accountForm.current_username || 'admin'" class="input" disabled style="background:var(--bg-subtle)" />
        </div>
        <div class="field">
          <label>当前密码（必填校验）</label>
          <input v-model="accountForm.current_password" type="password" class="input" autocomplete="current-password" placeholder="输入当前登录密码" />
        </div>
        <div class="field">
          <label>新账号（留空则不修改）</label>
          <input v-model="accountForm.new_username" type="text" class="input" minlength="2" maxlength="32" placeholder="例如：zack" />
        </div>
        <div class="field">
          <label>新密码（留空则不修改，至少 6 位）</label>
          <input v-model="accountForm.new_password" type="password" class="input" minlength="6" autocomplete="new-password" placeholder="留空表示仅改账号或保持原密码" />
        </div>
      </div>
    </div>

    <!-- WeCom App Push (Recommended, MP-style) -->
    <div class="card">
      <div class="card-title">
        <span>企微自建应用推送（推荐 · 复刻 MP 模式，零外部依赖）</span>
        <div style="display:flex;align-items:center;gap:10px">
          <label class="checkbox-row"><input type="checkbox" v-model="settings.notifications.wecom_app.enabled" /> 启用</label>
          <button class="btn btn-sm" :disabled="testing" @click="sendTestNotify">
            {{ testing ? '发送中…' : '发送测试通知' }}
          </button>
        </div>
      </div>
      <div v-if="testResult" class="banner mb-2" :class="testResult.notify_status === 'sent' ? 'banner-ok' : 'banner-warn'">
        测试通知结果：<strong>{{ testResult.notify_status }}</strong>
        <span v-if="testResult.notify_error"> — {{ testResult.notify_error }}</span>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>CorpID</label>
          <input v-model="settings.notifications.wecom_app.corpid" class="input" placeholder="ww..." />
        </div>
        <div class="field">
          <label>AgentID</label>
          <input v-model="settings.notifications.wecom_app.agentid" class="input" placeholder="1000006" />
        </div>
        <div class="field">
          <label>CorpSecret（留空则不修改）</label>
          <input
            v-model="secretInputs.wecom_corpsecret"
            type="password"
            class="input"
            :placeholder="masked.wecom_corpsecret ? `已配置（${masked.wecom_corpsecret}）` : '请输入 CorpSecret'"
          />
        </div>
        <div class="field">
          <label>接收人（默认 @all）</label>
          <input v-model="settings.notifications.wecom_app.touser" class="input" />
        </div>
        <div class="field">
          <label>企微 API 代理地址</label>
          <input v-model="settings.notifications.wecom_app.proxy_url" class="input" placeholder="https://qyapi.weixin.qq.com" />
        </div>
        <div class="field">
          <label>消息格式</label>
          <select v-model="settings.notifications.wecom_app.msg_type" class="select">
            <option value="text">纯文本（微信端兼容性最稳）</option>
            <option value="news">单条图文卡片</option>
          </select>
        </div>
      </div>
    </div>

    <!-- Optional WeCom Bot & Generic Webhook -->
    <div class="card">
      <div class="card-title"><span>辅助推送渠道（可选）</span></div>
      <div class="form-grid">
        <div class="field">
          <label class="checkbox-row">
            <input type="checkbox" v-model="settings.notifications.wecom_bot.enabled" />
            启用企微群机器人 Webhook
          </label>
          <input
            v-model="secretInputs.wecom_bot_url"
            type="password"
            class="input mt-2"
            :placeholder="masked.wecom_bot_url ? `已配置（${masked.wecom_bot_url}）` : '留空不修改'"
          />
        </div>
        <div class="field">
          <label class="checkbox-row">
            <input type="checkbox" v-model="settings.notifications.generic_webhook.enabled" />
            启用通用 HTTP Webhook
          </label>
          <input v-model="settings.notifications.generic_webhook.url" class="input mt-2" placeholder="https://..." />
          <input
            v-model="secretInputs.generic_webhook_secret"
            type="password"
            class="input mt-2"
            :placeholder="masked.generic_webhook_secret ? `签名密钥已配置（${masked.generic_webhook_secret}）` : '可选 HMAC secret'"
          />
        </div>
      </div>
    </div>

    <!-- Audiobookshelf Optional Chapter Sync -->
    <div class="card">
      <div class="card-title">
        <span>Audiobookshelf 章节自动追加（可选 · 默认关闭）</span>
        <div style="display:flex;align-items:center;gap:10px">
          <label class="checkbox-row"><input type="checkbox" v-model="settings.abs.enabled" /> 启用</label>
          <button class="btn btn-sm" :disabled="testingAbs" @click="testAbsConn">
            {{ testingAbs ? '测试中…' : '测试 ABS 连接' }}
          </button>
        </div>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>ABS 服务地址</label>
          <input v-model="settings.abs.url" class="input" placeholder="http://192.168.31.223:3030" />
        </div>
        <div class="field">
          <label>ABS API Token（留空不修改）</label>
          <input
            v-model="secretInputs.abs_token"
            type="password"
            class="input"
            :placeholder="masked.abs_token ? `已配置（${masked.abs_token}）` : '请输入 ABS API Token'"
          />
        </div>
      </div>
      <div class="field-hint mt-2">
        连载续更完成或在「书库与续更」手动点击 ABS 补章时，会自动备份旧章节 JSON 后按新增音轨追加章节，且<strong>绝不触发库重扫</strong>。
      </div>
    </div>

    <!-- Agent API Access -->
    <div class="card">
      <div class="card-title">
        <span>Agent API 接入（供 ZCode / ClaudeCode / 脚本操控）</span>
        <div class="btn-row">
          <a href="/docs" target="_blank" rel="noopener" class="btn btn-sm">OpenAPI 文档</a>
          <a href="/openapi.json" target="_blank" rel="noopener" class="btn btn-sm">OpenAPI JSON</a>
          <button class="btn btn-sm btn-danger-outline" :disabled="rotatingKey" @click="rotateApiKey">
            {{ rotatingKey ? '轮换中…' : '重新生成 API Key' }}
          </button>
        </div>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>当前 API Key（脱敏显示）</label>
          <input :value="apiKeyInfo.api_key_masked || '未配置'" class="input" disabled style="background:var(--bg-subtle)" />
        </div>
        <div class="field">
          <label>鉴权请求头（二选一）</label>
          <input value="Authorization: Bearer <API_KEY> 或 X-API-Key: <API_KEY>" class="input" disabled style="background:var(--bg-subtle)" />
        </div>
      </div>
      <div v-if="newlyRotatedKey" class="banner banner-ok mt-3" style="margin-bottom:0">
        <div><strong>新 API Key（仅本次完整显示，旧 Key 已失效）：</strong></div>
        <div style="display:flex;gap:8px;align-items:center;margin-top:6px;flex-wrap:wrap">
          <code style="word-break:break-all;background:var(--bg-elev);padding:4px 8px;border-radius:6px;border:1px solid var(--ok-border)">{{ newlyRotatedKey }}</code>
          <button class="btn btn-sm btn-primary" @click="copyNewKey">复制</button>
        </div>
      </div>
      <div class="field-hint mt-2">
        编排接口：<code>GET /api/agent/overview</code>、<code>GET /api/agent/library</code>（只读盘库去重）、<code>POST /api/agent/quick-order</code>（支持 <code>dry_run</code>，正式创建任务强制试水门禁）。
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api, showToast } from '../api/client'
import ConcurrencyWarningModal from '../components/ConcurrencyWarningModal.vue'

const saving = ref(false)
const showConcurrencyWarn = ref(false)
const testing = ref(false)
const testingAbs = ref(false)
const testResult = ref(null)
const rotatingKey = ref(false)
const newlyRotatedKey = ref('')
const apiKeyInfo = reactive({ configured: false, api_key_masked: '' })

const FOLDER_PRESETS = [
  { value: '{title} - {narrator}', label: '书名在前 - 演播者（默认）' },
  { value: '{narrator} - {title}', label: '演播者在前 - 书名' },
  { value: '{title}', label: '仅书名（不含演播者）' },
  { value: '{title}[{source}-{album_id}]', label: '书名[平台-ID]' },
]
const NAMING_PRESETS = [
  { value: '{index:04d} - {title}', label: '序号 - 集标题（默认）' },
  { value: '{index:04d}', label: '仅 4 位序号（0004.mp3）' },
  { value: '{album} - {index:04d} - {title}', label: '书名 - 序号 - 集标题' },
  { value: '{index:04d}_{title}', label: '序号_集标题' },
]

const settings = reactive({
  auto_finalize: false,
  auto_clean_names: true,
  write_book_metadata: true,
  embed_audio_metadata: true,
  naming_template: '{index:04d} - {title}',
  folder_template: '{title} - {narrator}',
  default_risk_profile: 'conservative',
  subscription_check_hour: 10,
  account_health_check_hours: 6,
  global_max_concurrency: 2,
  allow_same_source_concurrency: false,
  qq_daily_limit: 1500,
  trial_min_duration_sec: 180,
  transcode_max_kbps: 320,
  disk_low_space_gb: 50,
  abs: { enabled: false, url: '' },
  notifications: {
    wecom_app: {
      enabled: false,
      corpid: '',
      agentid: '',
      touser: '@all',
      proxy_url: 'https://qyapi.weixin.qq.com',
      msg_type: 'text',
    },
    wecom_bot: { enabled: false },
    generic_webhook: { enabled: false, url: '' },
  },
})

const folderPreset = ref('{title} - {narrator}')
const namingPreset = ref('{index:04d} - {title}')

function syncPresetsFromSettings() {
  const ft = settings.folder_template || '{title} - {narrator}'
  folderPreset.value = FOLDER_PRESETS.some((p) => p.value === ft) ? ft : '__custom__'
  const nt = settings.naming_template || '{index:04d} - {title}'
  namingPreset.value = NAMING_PRESETS.some((p) => p.value === nt) ? nt : '__custom__'
}

function applyFolderPreset() {
  if (folderPreset.value !== '__custom__') settings.folder_template = folderPreset.value
}

function applyNamingPreset() {
  if (namingPreset.value !== '__custom__') settings.naming_template = namingPreset.value
}

function clampQqDailyLimit() {
  const n = Number(settings.qq_daily_limit)
  if (!Number.isFinite(n)) settings.qq_daily_limit = 1500
  else settings.qq_daily_limit = Math.max(500, Math.min(3000, Math.round(n / 50) * 50))
}

const namingPreview = computed(() => {
  const book = settings.auto_clean_names ? '第九特区' : '第九特区丨头陀渊演播丨搞笑热血都市'
  const narr = '头陀渊讲故事'
  const ep = settings.auto_clean_names
    ? '第1集 初来乍到'
    : '第九特区 第1集 初来乍到（请订阅，转发，五星好评哦～）'
  const folder = (settings.folder_template || '{title} - {narrator}')
    .replace('{title}', book)
    .replace('{narrator}', narr)
    .replace('{source}', 'xima')
    .replace('{album_id}', '77855794')
  const file = (settings.naming_template || '{index:04d} - {title}')
    .replace('{index:04d}', '0004')
    .replace('{title}', ep)
    .replace('{album}', book)
    .replace('{narrator}', narr)
  return `${folder} / ${file}.mp3`
})

const secretInputs = reactive({
  wecom_corpsecret: '',
  wecom_bot_url: '',
  generic_webhook_secret: '',
  abs_token: '',
})

const masked = reactive({
  wecom_corpsecret: '',
  wecom_bot_url: '',
  generic_webhook_secret: '',
  abs_token: '',
})

function applyResponse(res) {
  const s = res.settings || {}
  Object.assign(settings, s, {
    abs: { ...settings.abs, ...(s.abs || {}) },
    notifications: {
      wecom_app: { ...settings.notifications.wecom_app, ...(s.notifications?.wecom_app || {}) },
      wecom_bot: { ...settings.notifications.wecom_bot, ...(s.notifications?.wecom_bot || {}) },
      generic_webhook: { ...settings.notifications.generic_webhook, ...(s.notifications?.generic_webhook || {}) },
    },
  })
  const sec = res.secrets || {}
  syncPresetsFromSettings()
  masked.wecom_corpsecret = sec.notifications?.wecom_app?.corpsecret || ''
  masked.wecom_bot_url = sec.notifications?.wecom_bot?.webhook_url || ''
  masked.generic_webhook_secret = sec.notifications?.generic_webhook?.secret || ''
  masked.abs_token = sec.abs?.token || ''
}

const accountForm = reactive({
  current_username: '',
  current_password: '',
  new_username: '',
  new_password: '',
})
const savingCreds = ref(false)

function onToggleSameSource(e) {
  const checked = e.target.checked
  if (checked) {
    e.target.checked = false
    showConcurrencyWarn.value = true
  } else {
    settings.allow_same_source_concurrency = false
  }
}

function confirmSameSource() {
  settings.allow_same_source_concurrency = true
  showConcurrencyWarn.value = false
}

async function load() {
  try {
    const [res, keyRes, meRes] = await Promise.all([
      api.get('/api/settings'),
      api.get('/api/auth/api-key'),
      api.get('/api/auth/me'),
    ])
    applyResponse(res)
    Object.assign(apiKeyInfo, keyRes || {})
    accountForm.current_username = meRes?.user || 'admin'
  } catch (e) {
    showToast(e.message, 'err')
  }
}

async function updateCredentials() {
  if (!accountForm.current_password) {
    showToast('请先输入当前登录密码', 'warn')
    return
  }
  if (!accountForm.new_username.trim() && !accountForm.new_password) {
    showToast('请至少填写新账号或新密码', 'warn')
    return
  }
  savingCreds.value = true
  try {
    const payload = { current_password: accountForm.current_password }
    if (accountForm.new_username.trim()) payload.new_username = accountForm.new_username.trim()
    if (accountForm.new_password) payload.new_password = accountForm.new_password
    const res = await api.post('/api/auth/credentials', payload)
    accountForm.current_username = res.user || accountForm.current_username
    accountForm.current_password = ''
    accountForm.new_username = ''
    accountForm.new_password = ''
    showToast('账号凭据已更新并刷新登录会话', 'ok')
  } catch (e) {
    showToast(`更新失败：${e.message}`, 'err')
  } finally {
    savingCreds.value = false
  }
}

async function rotateApiKey() {
  if (!window.confirm('重新生成 API Key 后，旧 Key 将立即失效。确定继续吗？')) return
  rotatingKey.value = true
  try {
    const res = await api.post('/api/auth/api-key/rotate')
    newlyRotatedKey.value = res.api_key || ''
    apiKeyInfo.api_key_masked = res.api_key_masked || ''
    apiKeyInfo.configured = true
    showToast('新 API Key 已生成，请立即复制保存', 'ok')
  } catch (e) {
    showToast(`轮换失败：${e.message}`, 'err')
  } finally {
    rotatingKey.value = false
  }
}

async function copyNewKey() {
  if (!newlyRotatedKey.value) return
  try {
    await navigator.clipboard.writeText(newlyRotatedKey.value)
    showToast('已复制到剪贴板', 'ok')
  } catch {
    showToast('复制失败，请手动选中复制', 'warn')
  }
}

async function save() {
  saving.value = true
  try {
    const secretsPatch = {}
    if (secretInputs.wecom_corpsecret.trim()) {
      secretsPatch.notifications = secretsPatch.notifications || {}
      secretsPatch.notifications.wecom_app = { corpsecret: secretInputs.wecom_corpsecret.trim() }
    }
    if (secretInputs.wecom_bot_url.trim()) {
      secretsPatch.notifications = secretsPatch.notifications || {}
      secretsPatch.notifications.wecom_bot = { webhook_url: secretInputs.wecom_bot_url.trim() }
    }
    if (secretInputs.generic_webhook_secret.trim()) {
      secretsPatch.notifications = secretsPatch.notifications || {}
      secretsPatch.notifications.generic_webhook = { secret: secretInputs.generic_webhook_secret.trim() }
    }
    if (secretInputs.abs_token.trim()) {
      secretsPatch.abs = { token: secretInputs.abs_token.trim() }
    }

    const res = await api.put('/api/settings', {
      settings: JSON.parse(JSON.stringify(settings)),
      secrets: Object.keys(secretsPatch).length ? secretsPatch : null,
    })
    applyResponse(res)
    // Clear password input boxes after saving
    secretInputs.wecom_corpsecret = ''
    secretInputs.wecom_bot_url = ''
    secretInputs.generic_webhook_secret = ''
    secretInputs.abs_token = ''
    showToast('设置已保存', 'ok')
  } catch (e) {
    showToast(`保存失败：${e.message}`, 'err')
  } finally {
    saving.value = false
  }
}

async function sendTestNotify() {
  testing.value = true
  testResult.value = null
  try {
    testResult.value = await api.post('/api/settings/test-notify')
    showToast(
      testResult.value.notify_status === 'sent' ? '测试通知已送达' : `测试结果：${testResult.value.notify_status}`,
      testResult.value.notify_status === 'sent' ? 'ok' : 'warn'
    )
  } catch (e) {
    showToast(e.message, 'err')
  } finally {
    testing.value = false
  }
}

async function testAbsConn() {
  testingAbs.value = true
  try {
    const res = await api.post('/api/settings/test-abs')
    const n = (res.libraries || []).length
    showToast(`ABS 连接正常，检测到 ${n} 个媒体库`, 'ok')
  } catch (e) {
    showToast(`ABS 连接失败：${e.message}`, 'err')
  } finally {
    testingAbs.value = false
  }
}

onMounted(load)
</script>

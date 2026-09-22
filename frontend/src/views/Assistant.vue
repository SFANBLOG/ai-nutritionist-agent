<template>
  <div class="flex flex-col h-[calc(100vh-140px)] bg-white rounded-lg shadow-sm">
    <!-- 头部 -->
    <div class="flex items-center justify-between px-5 py-3 border-b border-gray-100">
      <div>
        <div class="font-semibold text-gray-800">🤖 AI 营养助手</div>
        <div class="text-xs text-gray-400">
          A2A 三代理协作 · MCP 工具层 · 记忆系统
          <span v-if="meta.intent" class="ml-2">
            <el-tag size="small" type="success" effect="plain">{{ meta.intent_label }}</el-tag>
            <el-tag size="small" class="ml-1" effect="plain">{{ meta.agent }}</el-tag>
          </span>
        </div>
      </div>
      <el-button size="small" text type="danger" @click="clearSession">清空短期记忆</el-button>
    </div>

    <!-- 消息区 -->
    <div ref="listRef" class="flex-1 overflow-y-auto px-5 py-4 space-y-4">
      <div v-if="!messages.length" class="text-center text-gray-400 pt-16">
        <p class="mb-4">试试这样问我:</p>
        <div class="flex flex-wrap justify-center gap-2">
          <el-tag
            v-for="q in quickPrompts" :key="q" class="cursor-pointer" effect="plain"
            @click="send(q)"
          >{{ q }}</el-tag>
        </div>
      </div>

      <div v-for="(m, i) in messages" :key="i" :class="m.role === 'user' ? 'flex justify-end' : 'flex justify-start'">
        <div
          :class="[
            'max-w-[78%] rounded-xl px-4 py-2.5 text-sm leading-6 whitespace-pre-wrap',
            m.role === 'user' ? 'bg-emerald-600 text-white' : 'bg-gray-100 text-gray-800'
          ]"
        >
          {{ m.content }}<span v-if="m.streaming" class="typing-cursor">▍</span>
          <div v-if="m.steps && m.steps.length" class="mt-2 text-xs text-gray-400 border-t border-gray-200 pt-1">
            <div v-for="(s, j) in m.steps" :key="j">⚙ {{ s }}</div>
          </div>
        </div>
      </div>

      <div v-if="pending" class="flex justify-start">
        <div class="bg-gray-100 rounded-xl px-4 py-2.5 text-sm text-gray-400">思考中…</div>
      </div>
    </div>

    <!-- 输入区 -->
    <div class="px-5 py-3 border-t border-gray-100">
      <div class="flex gap-2">
        <el-input
          v-model="draft"
          placeholder="描述你的饮食问题,如:帮我生成三天减脂食谱 / 今天午餐吃了鸡胸肉和西兰花"
          :disabled="pending"
          maxlength="2000"
          @keyup.enter="send()"
        />
        <el-button type="success" :loading="pending" @click="send()">发送</el-button>
      </div>
      <div class="text-xs text-gray-300 mt-1">Enter 发送 · 回答仅供健康管理参考,不能替代医疗诊断</div>
    </div>
  </div>
</template>

<script setup>
import { nextTick, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api'

const quickPrompts = [
  '帮我生成三天减脂食谱',
  '鸡蛋的蛋白质高吗',
  '今天午餐吃了鸡胸肉和西兰花',
  '这周蛋白质摄入够不够',
  '我对花生过敏,能不能吃这块蛋糕'
]

const messages = ref([])
const draft = ref('')
const pending = ref(false)
const listRef = ref(null)
const meta = ref({})

const scrollToBottom = async () => {
  await nextTick()
  if (listRef.value) listRef.value.scrollTop = listRef.value.scrollHeight
}

// 解析 SSE 帧:"event: x\ndata: {...}\n\n"
const parseFrames = (buffer) => {
  const frames = buffer.split('\n\n')
  const rest = frames.pop() // 末段可能不完整,留待下次
  const events = []
  for (const f of frames) {
    let name = 'message'
    let data = ''
    for (const line of f.split('\n')) {
      if (line.startsWith('event:')) name = line.slice(6).trim()
      else if (line.startsWith('data:')) data += line.slice(5).trim()
    }
    if (data) {
      try { events.push({ name, payload: JSON.parse(data) }) } catch { /* 忽略坏帧 */ }
    }
  }
  return { events, rest }
}

const send = async (text) => {
  const content = (text ?? draft.value).trim()
  if (!content || pending.value) return
  draft.value = ''
  messages.value.push({ role: 'user', content })
  pending.value = true
  scrollToBottom()

  const holder = { role: 'assistant', content: '', streaming: false, steps: null }
  try {
    const resp = await fetch('/api/agent/chat/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${localStorage.getItem('token') || ''}`
      },
      body: JSON.stringify({ message: content })
    })
    if (!resp.ok) {
      let detail = `请求失败(${resp.status})`
      try { detail = (await resp.json()).detail || detail } catch { /* SSE 错误体非 JSON */ }
      if (resp.status === 429) ElMessage.warning(detail)
      else ElMessage.error(detail)
      pending.value = false
      return
    }
    messages.value.push(holder)
    holder.streaming = true
    const reader = resp.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const { events, rest } = parseFrames(buffer)
      buffer = rest
      for (const { name, payload } of events) {
        if (name === 'meta') {
          meta.value = payload
          holder.steps = payload.steps
        } else if (name === 'delta') {
          holder.content += payload.text
          scrollToBottom()
        } else if (name === 'done') {
          holder.content = payload.answer
          holder.streaming = false
        } else if (name === 'error') {
          holder.streaming = false
          ElMessage.error(payload.message)
        }
      }
    }
  } catch (e) {
    holder.streaming = false
    ElMessage.error('连接中断,请重试')
  } finally {
    pending.value = false
    scrollToBottom()
  }
}

const clearSession = async () => {
  try {
    await api.agent.clearSession()
    ElMessage.success('短期记忆已清空')
  } catch { /* 拦截器已提示 */ }
}

onMounted(() => {
  meta.value = {}
})
</script>

<style scoped>
.typing-cursor {
  animation: blink 0.9s steps(2) infinite;
  color: #10b981;
}
@keyframes blink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0; }
}
</style>

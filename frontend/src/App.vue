<script setup lang="ts">
import { computed, onMounted, provide, ref } from 'vue'
import ChatView from './views/ChatView.vue'
import DocsView from './views/DocsView.vue'
import EvalView from './views/EvalView.vue'
import SettingsView from './views/SettingsView.vue'
import { api } from './api/client'

type Tab = 'chat' | 'docs' | 'eval' | 'settings'
const tab = ref<Tab>('chat')
const health = ref<any>(null)

const tabs: { key: Tab; label: string; ico: string; title: string; desc: string }[] = [
  { key: 'chat', label: '智能问答', ico: '◈', title: '智能问答', desc: '严格依据知识库作答 · 证据不足自动拒答 · 答案可追溯' },
  { key: 'docs', label: '文档管理', ico: '▤', title: '文档管理', desc: '上传文档 · 解析入库 · 查看切片 · 删除同步清索引' },
  { key: 'eval', label: '测试评估', ico: '✓', title: '测试评估', desc: '自测题管理 · 真实执行 · 人工判定 · 结果统计' },
  { key: 'settings', label: '系统设置', ico: '⚙', title: '系统设置', desc: '底座与模型配置状态 · 健康检查' },
]
const current = computed(() => tabs.find(t => t.key === tab.value)!)

const toast = ref<{ text: string; error?: boolean } | null>(null)
let timer: number | undefined
function showToast(text: string, error = false) {
  toast.value = { text, error }
  if (timer) window.clearTimeout(timer)
  timer = window.setTimeout(() => (toast.value = null), 2600)
}
provide('toast', showToast)

async function refreshHealth() {
  try { health.value = await api.health() } catch { health.value = null }
}
onMounted(refreshHealth)
provide('refreshHealth', refreshHealth)
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-logo">知</div>
        <div>
          <div class="brand-name">知识库问答助手</div>
          <div class="brand-sub">通信业务 · 严格基于证据</div>
        </div>
      </div>
      <nav class="nav">
        <button v-for="t in tabs" :key="t.key" class="nav-item" :class="{ active: tab === t.key }" @click="tab = t.key">
          <span class="ico">{{ t.ico }}</span>{{ t.label }}
        </button>
      </nav>
      <div class="sidebar-foot">
        <div><span class="dot" :class="health?.services?.llm_configured ? 'ok' : 'warn'"></span>对话模型 {{ health?.services?.llm_configured ? '已配置' : '未配置' }}</div>
        <div style="margin-top: 6px"><span class="dot" :class="health?.services?.embedding_configured ? 'ok' : 'warn'"></span>向量模型 {{ health?.services?.embedding_configured ? '已配置' : '未配置' }}</div>
        <div style="margin-top: 6px"><span class="dot" :class="health?.services?.rag_base_reachable ? 'ok' : 'warn'"></span>FastGPT 底座 {{ health?.services?.rag_base_reachable ? '在线' : '离线' }}</div>
      </div>
    </aside>
    <div class="main">
      <header class="topbar">
        <div>
          <div class="page-title">{{ current.title }}</div>
          <div class="page-desc">{{ current.desc }}</div>
        </div>
        <div class="row">
          <span class="pill blue">{{ health?.documents ?? '–' }} 篇文档 · {{ health?.chunks ?? '–' }} 个切片</span>
        </div>
      </header>
      <main class="content">
        <ChatView v-if="tab === 'chat'" />
        <DocsView v-else-if="tab === 'docs'" />
        <EvalView v-else-if="tab === 'eval'" />
        <SettingsView v-else />
      </main>
    </div>
    <transition name="fade">
      <div v-if="toast" class="toast" :class="{ error: toast.error }">{{ toast.text }}</div>
    </transition>
  </div>
</template>

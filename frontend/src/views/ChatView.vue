<script setup lang="ts">
import { inject, nextTick, ref } from 'vue'
import { api, ApiError } from '../api/client'
import type { AskResult } from '../types'

type Msg =
  | { role: 'user'; text: string }
  | { role: 'ai'; loading?: boolean; result?: AskResult; error?: string }

const toast = inject<(t: string, e?: boolean) => void>('toast', () => {})
const messages = ref<Msg[]>([])
const input = ref('')
const sending = ref(false)
const scroller = ref<HTMLElement | null>(null)
const sessionId = ref<string | undefined>(undefined)

const suggestions = [
  '青春卡月租多少钱？',
  '青春卡合约期多久，提前解约怎么收费？',
  '客户嫌套餐太贵，怎么回应？',
  '暑期校园礼包首月加赠多少流量？',
  '青春卡和星耀卡分别包含多少通话分钟？',
  '会员权益每月几号前要领取？',
  '量子纠缠通信套餐多少钱？',
]

async function scrollToBottom() {
  await nextTick()
  scroller.value?.scrollTo({ top: scroller.value.scrollHeight, behavior: 'smooth' })
}

async function send(text?: string) {
  const q = (text ?? input.value).trim()
  if (!q || sending.value) return
  input.value = ''
  messages.value.push({ role: 'user', text: q })
  const aiMsg: Msg = { role: 'ai', loading: true }
  messages.value.push(aiMsg)
  sending.value = true
  scrollToBottom()
  try {
    const res = await api.ask(q, sessionId.value)
    if (res.session_id) sessionId.value = res.session_id
    aiMsg.loading = false
    aiMsg.result = res
  } catch (e: any) {
    aiMsg.loading = false
    if (e instanceof ApiError && e.code === 'llm_not_configured') {
      aiMsg.error = '对话模型未配置：请在 deploy/.env 中配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 后重启后端。当前无法给出真实回答（系统不会返回假回答）。'
    } else {
      aiMsg.error = e?.message || '请求失败，请检查后端服务是否在线'
    }
  } finally {
    sending.value = false
    scrollToBottom()
  }
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}
function autoGrow(e: Event) {
  const el = e.target as HTMLTextAreaElement
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 120) + 'px'
}
function scoreTag(s: Record<string, number | undefined>) {
  const parts: string[] = []
  if (s.rerank !== undefined) parts.push(`rerank ${s.rerank.toFixed(3)}`)
  if (s.bm25) parts.push(`bm25 ${s.bm25}`)
  if (s.dense) parts.push(`vec ${s.dense}`)
  return parts.join(' · ')
}
function refusalLabel(cat?: string) {
  return ({
    no_relevant_content: '① 库中无相关内容',
    key_fact_missing: '② 有相关内容但关键事实缺失',
    internal_conflict: '③ 资料内部矛盾',
    ocr_low_confidence: '④ OCR 低置信度 · 需核对原图',
    safety_block: '安全拦截 · 提示注入',
    ambiguous_reference: '需要澄清指代',
    validation_failed: '校验拦截 · 回答未通过证据校验',
    invalid_question: '无效问题',
  } as Record<string, string>)[cat || ''] || '已拒答'
}
function refusalClass(cat?: string) {
  if (cat === 'no_relevant_content' || cat === 'key_fact_missing') return 'blue'
  if (cat === 'ocr_low_confidence') return 'violet'
  return 'amber'
}
function isCustomer(r: AskResult) {
  // 客户档：后端不返回 citations/evidence/claims/conflicts；界面只显示回答与人话拒答原因
  return r.display_mode === 'customer' || !('citations' in r)
}
function typeLabel(t: string) {
  return ({ qa: '问答对', table: '表格', ocr: 'OCR', text: '正文' } as Record<string, string>)[t] || t
}
function copyAnswer(text: string) {
  navigator.clipboard?.writeText(text).then(() => toast('已复制回答'))
}
</script>

<template>
  <div class="chat-wrap">
    <div v-if="messages.length === 0" class="card hero">
      <h2>问点什么？我只回答有据可查的内容</h2>
      <p>每个回答都会标注它来自哪份文档的哪一段；知识库没有依据时会明确拒答，不会编造。</p>
      <div class="suggests">
        <button v-for="s in suggestions" :key="s" class="suggest" @click="send(s)">{{ s }}</button>
      </div>
    </div>

    <div ref="scroller" class="chat-wrap" style="margin: 0; padding-bottom: 0">
      <template v-for="(m, i) in messages" :key="i">
        <div v-if="m.role === 'user'" class="msg user">
          <div class="bubble-user">{{ m.text }}</div>
        </div>

        <div v-else class="msg">
          <div class="avatar-ai">AI</div>
          <div class="msg-body">
            <div v-if="m.loading" class="card answer-card">
              <span class="typing"><i></i><i></i><i></i></span>
              <span class="muted small" style="margin-left: 8px">正在检索证据并校验回答…</span>
            </div>

            <div v-else-if="m.error" class="alert error">{{ m.error }}</div>

            <div v-else-if="m.result" class="card answer-card">
              <!-- 拒答 -->
              <template v-if="m.result.refused">
                <div class="refused-box">
                  <div class="refused-icon">!</div>
                  <div style="flex: 1">
                    <div class="row wrap" style="gap: 8px; margin-bottom: 4px">
                      <span class="pill" :class="refusalClass(m.result.refusal_category)">拒答 · {{ refusalLabel(m.result.refusal_category) }}</span>
                      <span class="pill" v-if="!isCustomer(m.result) && m.result.refusal_code && m.result.refusal_code !== m.result.refusal_category">{{ m.result.refusal_code }}</span>
                    </div>
                    <div class="answer-text" style="color: var(--text-2)">{{ m.result.answer }}</div>
                    <div class="muted small" style="margin-top: 6px">
                      原因：{{ m.result.refusal_reason || '证据不足' }}
                    </div>
                  </div>
                </div>

                <div v-if="!isCustomer(m.result) && m.result.conflicts?.length" class="alert warn" style="margin-top: 12px; flex-direction: column">
                  <strong style="font-size: 13px">
                    {{ m.result.refusal_category === 'ocr_low_confidence' ? '以下低置信度 OCR 证据需核对原图：' : '冲突双方出处如下，请人工核验：' }}
                  </strong>
                  <div v-for="(c, ci) in m.result.conflicts" :key="ci" class="cite-item" style="width: 100%; background: #fffdf8">
                    <template v-if="c.sources?.length">
                      <div class="row wrap" style="gap: 6px; margin-bottom: 4px" v-if="c.note">
                        <span class="pill amber">{{ c.subject || c.type || '冲突' }}</span>
                        <span class="small" style="color: #8a5807">{{ c.note }}</span>
                      </div>
                      <div class="muted small" v-if="c.code === 'sum_mismatch'">总数口径：{{ c.stated_total }} ｜ 分项合计：{{ c.parts_sum }}</div>
                      <div v-for="(s, si) in c.sources" :key="si" style="border-left: 3px solid var(--warn); padding: 4px 0 4px 8px; margin-top: 6px">
                        <div class="cite-head">
                          <span class="cite-id" style="background: var(--warn)">{{ s.evidence_id || '—' }}</span>
                          <span>{{ s.doc_name }}</span>
                          <span class="pill amber" v-if="s.year">{{ s.year }} 年</span>
                          <span class="pill" v-if="s.claim">{{ s.claim }}</span>
                          <span class="pill violet" v-if="s.ocr_conf != null">OCR {{ s.ocr_conf }}</span>
                        </div>
                        <div class="cite-snippet">{{ s.snippet }}</div>
                        <div class="muted small" v-if="s.image_path" style="word-break: break-all">原图：{{ s.image_path }}</div>
                      </div>
                    </template>
                    <template v-else>
                      <div class="cite-head">
                        <span class="cite-id" style="background: var(--warn)">{{ c.evidence_id }}</span>
                        <span>{{ c.doc_name }}</span>
                        <span class="pill amber" v-if="c.year">{{ c.year }} 年口径</span>
                        <span class="section-tag" v-if="c.page">第 {{ c.page }} 页</span>
                      </div>
                      <div class="cite-snippet">{{ c.snippet }}</div>
                      <div class="muted small" style="margin-top: 4px">{{ c.note }}</div>
                    </template>
                  </div>
                </div>
              </template>

              <!-- 正常回答 -->
              <template v-else>
                <div class="answer-text">{{ m.result.answer }}</div>

                <div v-if="!isCustomer(m.result) && m.result.claims?.length" class="claims">
                  <li v-for="(c, ci) in m.result.claims" :key="ci">
                    <span class="muted small" style="margin-top: 2px">✓</span>
                    <div class="claim-text">
                      {{ c.text }}
                      <span v-for="eid in c.evidence_ids" :key="eid" class="ev-chip">{{ eid }}</span>
                    </div>
                  </li>
                </div>

                <div class="answer-meta">
                  <span class="pill green">{{ isCustomer(m.result) ? '内容已核验' : '已通过证据与数字校验' }}</span>
                  <span class="pill">{{ m.result.latency_ms }} ms</span>
                  <span class="pill" v-if="!isCustomer(m.result) && m.result.retrieval_mode">检索：{{ m.result.retrieval_mode }}</span>
                  <span class="pill blue" v-if="!isCustomer(m.result) && m.result.reference_resolution?.is_reference">指代已解析 → {{ m.result.resolved_question }}</span>
                  <span class="pill" v-if="!isCustomer(m.result) && m.result.evidence_status">状态：{{ m.result.evidence_status }}</span>
                  <span class="pill" v-if="!isCustomer(m.result) && m.result.attempts && m.result.attempts > 1">重试 {{ m.result.attempts - 1 }} 次</span>
                  <span class="spacer"></span>
                  <button class="btn btn-sm btn-ghost" @click="copyAnswer(m.result.answer)">复制</button>
                </div>

                <details v-if="!isCustomer(m.result)" class="disclose" open>
                  <summary>引用出处（{{ m.result.citations.length }}）— 点击展开/收起原文片段</summary>
                  <div class="cite-list">
                    <div v-for="c in m.result.citations" :key="c.evidence_id" class="cite-item">
                      <div class="cite-head">
                        <span class="cite-id">{{ c.evidence_id }}</span>
                        <span>{{ c.doc_name }}</span>
                        <span class="pill" v-if="c.year">{{ c.year }} 年</span>
                        <span class="pill" v-if="c.version">{{ c.version }}</span>
                        <span class="pill violet" v-if="c.type === 'ocr'">OCR 识别</span>
                        <span class="pill amber" v-if="c.low_confidence">低置信度 · 请人工核验原图</span>
                        <span class="pill" v-if="c.page">第 {{ c.page }} 页</span>
                        <span class="section-tag" v-if="c.section">{{ c.section }}</span>
                      </div>
                      <div class="cite-snippet">{{ c.snippet }}</div>
                    </div>
                  </div>
                </details>
              </template>

              <div v-if="!isCustomer(m.result) && m.result.warnings?.length" class="alert info" style="margin-top: 10px; font-size: 12px; flex-direction: column">
                <div v-for="(w, wi) in m.result.warnings" :key="wi">· {{ w }}</div>
              </div>

              <details v-if="!isCustomer(m.result)" class="disclose" :open="m.result.refused">
                <summary>检索证据（{{ m.result.evidence?.length || 0 }} 条）与调试信息</summary>
                <div v-for="ev in m.result.evidence || []" :key="ev.evidence_id" class="ev-item">
                  <div class="row wrap" style="gap: 6px">
                    <span class="ev-chip" style="margin-left: 0">{{ ev.evidence_id }}</span>
                    <strong style="color: var(--text-2)">{{ ev.doc_name }}</strong>
                    <span class="pill" v-if="ev.type !== 'text'">{{ typeLabel(ev.type) }}</span>
                    <span class="pill" v-if="ev.year">{{ ev.year }} 年</span>
                    <span class="pill" v-if="ev.page">第 {{ ev.page }} 页</span>
                    <span class="pill violet" v-if="ev.ocr_conf != null">OCR {{ ev.ocr_conf }}</span>
                    <span class="section-tag">{{ scoreTag(ev.scores || {}) }}</span>
                  </div>
                  <div class="ev-text">{{ ev.text?.slice(0, 260) }}{{ (ev.text?.length || 0) > 260 ? '…' : '' }}</div>
                </div>
              </details>
            </div>
          </div>
        </div>
      </template>
    </div>

    <div class="composer">
      <div class="composer-box">
        <textarea
          v-model="input"
          rows="1"
          placeholder="输入你的问题，例如：青春卡月租多少钱？（Enter 发送，Shift+Enter 换行）"
          @keydown="onKeydown"
          @input="autoGrow"
        ></textarea>
        <button class="send-btn" :disabled="sending || !input.trim()" @click="send()" title="发送">➤</button>
      </div>
      <div class="small muted" style="text-align: center; margin-top: 8px">
        回答仅基于知识库检索到的证据；库外问题、证据不足或版本冲突时会拒答，不编造内容。
      </div>
    </div>
  </div>
</template>

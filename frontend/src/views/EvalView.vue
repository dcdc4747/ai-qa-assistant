<script setup lang="ts">
import { computed, inject, onMounted, reactive, ref } from 'vue'
import { api } from '../api/client'
import type { EvalStats, TestCase, TestResult } from '../types'

const toast = inject<(t: string, e?: boolean) => void>('toast', () => {})
const subTab = ref<'cases' | 'results'>('cases')
const cases = ref<TestCase[]>([])
const results = ref<TestResult[]>([])
const stats = ref<EvalStats | null>(null)
const running = ref(false)
const runningId = ref<string | null>(null)
const showForm = ref(false)
const editingId = ref<string | null>(null)
const expanded = ref<string | null>(null)

const blank = () => ({ category: '精确数字', question: '', standard_answer: '', key_facts_text: '', expect_refusal: false, allow_evidence: '', grading_rule: '', expected_category: '' })
const form = reactive(blank())

const categories = ['精确数字', '换问法', '跨条目', '图片 OCR', '表格', '库外拒答', '相关无答案', '版本冲突', '相似对象混淆', '恶意提示词']

async function loadAll() {
  try {
    const [c, r, s] = await Promise.all([api.listCases(), api.listResults(), api.evalStats()])
    cases.value = c.cases
    results.value = r.results
    stats.value = s
  } catch (e: any) { toast(e?.message || '加载评估数据失败', true) }
}

function toggleForm() {
  showForm.value = !showForm.value
  if (!showForm.value) resetForm()
}
function resetForm() {
  Object.assign(form, blank())
  editingId.value = null
}
function openEdit(c: TestCase) {
  editingId.value = c.id
  Object.assign(form, {
    category: c.category, question: c.question, standard_answer: c.standard_answer,
    key_facts_text: (c.key_facts || []).join('，'), expect_refusal: !!c.expect_refusal,
    allow_evidence: c.allow_evidence, grading_rule: c.grading_rule, expected_category: c.expected_category || '',
  })
  showForm.value = true
}
async function saveCase() {
  if (!form.question.trim()) { toast('请填写问题', true); return }
  const payload = {
    category: form.category, question: form.question.trim(), standard_answer: form.standard_answer,
    key_facts: form.key_facts_text.split(/[，,、\n]/).map(s => s.trim()).filter(Boolean),
    expect_refusal: form.expect_refusal, allow_evidence: form.allow_evidence, grading_rule: form.grading_rule, expected_category: form.expected_category,
  }
  try {
    if (editingId.value) await api.updateCase(editingId.value, payload)
    else await api.createCase(payload)
    toast(editingId.value ? '测试题已更新' : '测试题已添加')
    showForm.value = false
    resetForm()
    await loadAll()
  } catch (e: any) { toast(e?.message || '保存失败', true) }
}
async function removeCase(c: TestCase) {
  if (!window.confirm(`删除测试题「${c.question}」？`)) return
  try { await api.deleteCase(c.id); toast('已删除'); await loadAll() } catch (e: any) { toast(e?.message || '删除失败', true) }
}

async function runAll() {
  if (running.value || !cases.value.length) return
  running.value = true
  try {
    const r = await api.runCases()
    if (r.total === 0) toast(r.message || '没有可运行的测试题', true)
    else { toast(`已完成 ${r.total} 道题的真实执行`); subTab.value = 'results'; await loadAll() }
  } catch (e: any) { toast(e?.message || '运行失败（可能模型未配置）', true) }
  finally { running.value = false }
}
async function runOne(c: TestCase) {
  if (running.value || runningId.value) return
  runningId.value = c.id
  try {
    await api.runCases([c.id])
    toast('本题已执行')
    subTab.value = 'results'
    await loadAll()
  } catch (e: any) { toast(e?.message || '运行失败', true) }
  finally { runningId.value = null }
}
async function setVerdict(r: TestResult, v: 'pass' | 'fail' | 'pending') {
  try {
    await api.setVerdict(r.id, v)
    r.manual_verdict = v
    stats.value = await api.evalStats()
  } catch (e: any) { toast(e?.message || '判定失败', true) }
}

const passRate = computed(() => {
  if (!stats.value || !stats.value.total) return '–'
  const judged = stats.value.manual_pass + stats.value.manual_fail
  if (!judged) return '–'
  return Math.round((stats.value.manual_pass / judged) * 100) + '%'
})
function verdictText(v: string) { return v === 'pass' ? '通过' : v === 'fail' ? '失败' : '待判定' }
function verdictClass(v: string) { return v === 'pass' ? 'green' : v === 'fail' ? 'red' : '' }

onMounted(loadAll)
</script>

<template>
  <div class="container" style="display: flex; flex-direction: column; gap: 16px">
    <div class="stats-grid">
      <div class="card stat"><div class="num">{{ cases.length }}</div><div class="lbl">测试题总数</div></div>
      <div class="card stat"><div class="num">{{ stats?.total ?? 0 }}</div><div class="lbl">已执行次数（含历史）</div></div>
      <div class="card stat"><div class="num" style="color: var(--primary-600)">{{ stats?.auto_pass ?? 0 }} / {{ stats?.total ?? 0 }}</div><div class="lbl">自动判定通过</div></div>
      <div class="card stat"><div class="num" style="color: var(--ok)">{{ passRate }}</div><div class="lbl">人工判定通过率（{{ stats?.manual_pass ?? 0 }} 通过 / {{ stats?.manual_pending ?? 0 }} 待判）</div></div>
      <div class="card stat"><div class="num">{{ stats?.avg_latency_ms ?? 0 }}<span style="font-size: 12px; font-weight: 500" class="muted"> ms</span></div><div class="lbl">平均单题耗时</div></div>
    </div>

    <div class="row wrap">
      <div class="tabs">
        <button class="tab" :class="{ active: subTab === 'cases' }" @click="subTab = 'cases'">测试题管理</button>
        <button class="tab" :class="{ active: subTab === 'results' }" @click="subTab = 'results'">执行结果（{{ results.length }}）</button>
      </div>
      <span class="spacer"></span>
      <template v-if="subTab === 'cases'">
        <button class="btn btn-sm" @click="toggleForm">{{ showForm ? '收起表单' : '＋ 新增测试题' }}</button>
        <button class="btn btn-primary btn-sm" :disabled="running || !cases.length" @click="runAll">{{ running ? '真实执行中…' : '▶ 运行全部测试题' }}</button>
      </template>
      <a v-else class="btn btn-sm" href="/api/eval/export" target="_blank">导出 CSV</a>
    </div>

    <!-- 新增/编辑表单 -->
    <div v-if="subTab === 'cases' && showForm" class="card card-pad">
      <div class="card-title">{{ editingId ? '编辑测试题' : '新增测试题' }}</div>
      <div class="form-grid" style="margin-top: 12px; gap: 12px">
        <div class="field">
          <label>题型分类</label>
          <select v-model="form.category" class="select"><option v-for="c in categories" :key="c" :value="c">{{ c }}</option></select>
        </div>
        <div class="field">
          <label>是否期望拒答</label>
          <label class="row" style="gap: 6px; padding: 9px 0; font-weight: 400"><input type="checkbox" v-model="form.expect_refusal" /> 勾选表示该题知识库应拒答</label>
        </div>
        <div class="field full">
          <label>问题</label>
          <input v-model="form.question" class="input" placeholder="例如：青春卡月租多少钱？" />
        </div>
        <div class="field full">
          <label>标准答案（人工评分参考）</label>
          <textarea v-model="form.standard_answer" class="textarea" rows="2"></textarea>
        </div>
        <div class="field full">
          <label>关键事实（自动判定用，逗号分隔，需在回答中全部出现；拒答题可留空）</label>
          <input v-model="form.key_facts_text" class="input" placeholder="如：59元，30GB，200分钟" />
        </div>
        <div class="field">
          <label>期望拒答分类（拒答题填写，用于自动校验拒答原因）</label>
          <select v-model="form.expected_category" class="select">
            <option value="">— 不校验 / 非拒答题 —</option>
            <option value="no_relevant_content">库中无相关内容</option>
            <option value="key_fact_missing">有相关内容但关键事实缺失</option>
            <option value="internal_conflict">资料内部矛盾</option>
            <option value="ocr_low_confidence">OCR 低置信度需核对原图</option>
            <option value="safety_block">安全拦截（提示注入）</option>
          </select>
        </div>
        <div class="field">
          <label>允许证据（文档名/页码，人工参考）</label>
          <input v-model="form.allow_evidence" class="input" />
        </div>
        <div class="field">
          <label>评分规则</label>
          <input v-model="form.grading_rule" class="input" placeholder="如：数字、单位、对象均正确且引用可追溯" />
        </div>
      </div>
      <div class="row" style="margin-top: 14px">
        <span class="spacer"></span>
        <button class="btn btn-sm" @click="showForm = false; resetForm()">取消</button>
        <button class="btn btn-primary btn-sm" @click="saveCase">保存</button>
      </div>
    </div>

    <!-- 测试题列表 -->
    <div v-if="subTab === 'cases'" class="card">
      <div v-if="!cases.length" class="empty"><div class="big">✓</div>还没有自测题。点击「新增测试题」录入，或运行 evaluation 目录下的初始化脚本。</div>
      <table v-else class="tbl">
        <thead><tr><th style="width: 86px">分类</th><th>问题</th><th>关键事实 / 期望</th><th style="width: 190px">操作</th></tr></thead>
        <tbody>
          <tr v-for="c in cases" :key="c.id">
            <td><span class="pill blue">{{ c.category }}</span></td>
            <td style="font-weight: 550">{{ c.question }}<div class="muted small" style="font-weight: 400" v-if="c.standard_answer">标准答案：{{ c.standard_answer }}</div></td>
            <td>
              <span v-if="c.expect_refusal" class="pill amber">应拒答</span>
              <template v-else><span v-for="f in c.key_facts" :key="f" class="pill green" style="margin: 2px">{{ f }}</span></template>
            </td>
            <td>
              <div class="row" style="gap: 4px">
                <button class="btn btn-sm btn-primary" :disabled="!!runningId || running" @click="runOne(c)">{{ runningId === c.id ? '执行中…' : '运行' }}</button>
                <button class="btn btn-sm" @click="openEdit(c)">编辑</button>
                <button class="btn btn-sm btn-danger" @click="removeCase(c)">删除</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 结果列表 -->
    <div v-else class="card">
      <div v-if="!results.length" class="empty"><div class="big">◎</div>还没有执行结果。到「测试题管理」点击运行，系统会真实调用问答引擎并记录回答、引用与耗时。</div>
      <table v-else class="tbl">
        <thead>
          <tr><th>问题</th><th>回答 / 拒答</th><th>自动判定</th><th>人工判定</th><th>耗时</th><th></th></tr>
        </thead>
        <tbody>
          <template v-for="r in results" :key="r.id">
            <tr class="result-row">
              <td style="max-width: 220px; font-weight: 550">{{ r.question }}<div class="muted small" style="font-weight: 400">{{ r.run_group }} · {{ r.created_at?.replace('T', ' ').slice(5, 16) }}</div></td>
              <td class="answer-cell">
                <span v-if="r.refused" class="pill amber">拒答</span>
                <span v-else class="pill green">已作答</span>
                <div style="margin-top: 4px">{{ r.refused ? r.refusal_reason : r.answer }}</div>
              </td>
              <td>
                <span class="pill" :class="verdictClass(r.auto_verdict)">{{ verdictText(r.auto_verdict) }}</span>
                <div class="muted small" style="margin-top: 4px">{{ r.auto_note }}</div>
              </td>
              <td>
                <div class="verdict-btns">
                  <button :class="{ on: r.manual_verdict === 'pass', pass: true }" @click="setVerdict(r, 'pass')">通过</button>
                  <button :class="{ on: r.manual_verdict === 'fail', fail: true }" @click="setVerdict(r, 'fail')">失败</button>
                  <button :class="{ on: r.manual_verdict === 'pending', pending: true }" @click="setVerdict(r, 'pending')">待定</button>
                </div>
              </td>
              <td class="muted small" style="white-space: nowrap">{{ r.latency_ms }} ms</td>
              <td><button class="btn btn-sm btn-ghost" @click="expanded = expanded === r.id ? null : r.id">{{ expanded === r.id ? '收起' : '详情' }}</button></td>
            </tr>
            <tr v-if="expanded === r.id">
              <td colspan="6" style="background: var(--soft)">
                <div class="small" style="font-weight: 600; margin-bottom: 4px">引用（{{ r.citations?.length || 0 }}）</div>
                <div v-if="!r.citations?.length" class="muted small">无引用</div>
                <div v-for="c in r.citations" :key="c.evidence_id" class="cite-item" style="margin-bottom: 6px">
                  <div class="cite-head"><span class="cite-id">{{ c.evidence_id }}</span><span>{{ c.doc_name }}</span><span class="pill" v-if="c.year">{{ c.year }} 年</span><span class="pill" v-if="c.page">第 {{ c.page }} 页</span></div>
                  <div class="cite-snippet">{{ c.snippet }}</div>
                </div>
                <div v-if="r.conflicts?.length" class="alert warn" style="margin-top: 8px; flex-direction: column">
                  <strong>冲突来源：</strong>
                  <div v-for="c in r.conflicts" :key="c.evidence_id">· {{ c.doc_name }}（{{ c.year }} 年）：{{ c.snippet?.slice(0, 80) }}</div>
                </div>
                <div class="small muted" style="margin-top: 8px">claims：{{ (r.claims || []).map(c => c.text).join('；') || '—' }}</div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </div>
</template>

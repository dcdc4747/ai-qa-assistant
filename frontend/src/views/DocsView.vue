<script setup lang="ts">
import { inject, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { api } from '../api/client'
import type { ChunkItem, DocumentItem } from '../types'

const toast = inject<(t: string, e?: boolean) => void>('toast', () => {})
const docs = ref<DocumentItem[]>([])
const loading = ref(true)
const uploading = ref(false)
const dragOver = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const picked = ref<File[]>([])
const form = reactive({ year: '', version: '', access_level: 'team' })

const drawer = ref<{ open: boolean; doc?: DocumentItem; chunks: ChunkItem[]; loading: boolean }>({ open: false, chunks: [], loading: false })

let pollTimer: number | undefined

async function load() {
  try {
    const r = await api.listDocuments()
    docs.value = r.documents
  } catch (e: any) {
    toast(e?.message || '加载文档列表失败', true)
  } finally {
    loading.value = false
  }
  schedulePoll()
}
function schedulePoll() {
  if (pollTimer) window.clearTimeout(pollTimer)
  const busy = docs.value.some(d => ['uploaded', 'parsing', 'chunking', 'embedding'].includes(d.status))
  if (busy) pollTimer = window.setTimeout(load, 1800)
}

function onPick(e: Event) {
  const files = Array.from((e.target as HTMLInputElement).files || [])
  addFiles(files)
  ;(e.target as HTMLInputElement).value = ''
}
function onDrop(e: DragEvent) {
  dragOver.value = false
  addFiles(Array.from(e.dataTransfer?.files || []))
}
function addFiles(files: File[]) {
  for (const f of files) {
    if (!picked.value.some(p => p.name === f.name && p.size === f.size)) picked.value.push(f)
  }
}
function removePicked(i: number) { picked.value.splice(i, 1) }

async function upload() {
  if (!picked.value.length || uploading.value) return
  uploading.value = true
  try {
    const r = await api.uploadDocuments(picked.value, { ...form })
    const bad = r.documents.filter((d: any) => d.error)
    const ok = r.documents.length - bad.length
    picked.value = []
    if (ok) toast(`已接收 ${ok} 个文档，正在后台解析入库`)
    if (bad.length) toast(`${bad.length} 个文件被拒绝：${bad[0].error}`, true)
    await load()
  } catch (e: any) {
    toast(e?.message || '上传失败', true)
  } finally {
    uploading.value = false
  }
}

async function openChunks(d: DocumentItem) {
  drawer.value = { open: true, doc: d, chunks: [], loading: true }
  try {
    const r = await api.documentChunks(d.id)
    drawer.value = { open: true, doc: r.document, chunks: r.chunks, loading: false }
  } catch (e: any) {
    toast(e?.message || '加载切片失败', true)
    drawer.value.open = false
  }
}

async function retry(d: DocumentItem) {
  try {
    await api.retryDocument(d.id)
    toast('已重新提交解析')
    await load()
  } catch (e: any) { toast(e?.message || '重试失败', true) }
}

async function remove(d: DocumentItem) {
  if (!window.confirm(`确定删除《${d.filename}》？\n会同时清除它的全部切片与向量索引，删除后无法再被检索。`)) return
  try {
    const r = await api.deleteDocument(d.id)
    toast(r.verified_not_retrievable ? `已删除，清理 ${r.chunks_removed} 个切片并验证索引已清空` : '已删除（索引清理待确认）', !r.verified_not_retrievable)
    await load()
  } catch (e: any) { toast(e?.message || '删除失败', true) }
}

function statusLabel(s: string) {
  return ({ uploaded: '排队中', parsing: '解析中', chunking: '切片中', embedding: '向量化中', ready: '已完成', failed: '失败' } as Record<string, string>)[s] || s
}
function statusClass(s: string) {
  if (s === 'ready') return 'green'
  if (s === 'failed') return 'red'
  return 'blue'
}
function iconFor(d: DocumentItem) {
  const ext = (d.file_type || '').toLowerCase()
  if (ext === 'pdf') return { cls: 'pdf', label: 'PDF' }
  if (ext === 'docx' || ext === 'doc') return { cls: 'docx', label: 'DOC' }
  if (['png', 'jpg', 'jpeg', 'bmp', 'webp'].includes(ext)) return { cls: 'image', label: 'IMG' }
  if (ext === 'txt' || ext === 'md') return { cls: '', label: 'TXT' }
  return { cls: '', label: ext.toUpperCase().slice(0, 4) || 'FILE' }
}
function fmtSize(n: number) {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}
function typeLabel(t: string) {
  return ({ qa: '问答对', table: '表格', ocr: 'OCR 文字', text: '正文' } as Record<string, string>)[t] || t
}
function typeClass(t: string) {
  return ({ qa: 'blue', table: 'green', ocr: 'violet', text: '' } as Record<string, string>)[t] || ''
}

onMounted(load)
onBeforeUnmount(() => { if (pollTimer) window.clearTimeout(pollTimer) })
</script>

<template>
  <div class="container" style="display: flex; flex-direction: column; gap: 18px">
    <!-- 上传区 -->
    <div class="card card-pad upload-grid">
      <div>
        <div class="dropzone" :class="{ over: dragOver }" @click="fileInput?.click()"
             @dragover.prevent="dragOver = true" @dragleave.prevent="dragOver = false" @drop.prevent="onDrop">
          <div class="dz-ico">⬆</div>
          <div class="dz-title">拖拽文件到这里，或点击选择文件</div>
          <div class="dz-hint">支持 DOCX / PDF（含扫描件）/ 图片（PNG、JPG）/ TXT，可多选；旧版 .doc/.ppt 请先另存为 DOCX 或 PDF</div>
          <input ref="fileInput" type="file" multiple accept=".docx,.pdf,.png,.jpg,.jpeg,.bmp,.webp,.txt,.md" style="display: none" @change="onPick" />
        </div>
        <div v-if="picked.length" style="margin-top: 12px; display: flex; flex-direction: column; gap: 6px">
          <div v-for="(f, i) in picked" :key="f.name + f.size" class="row" style="background: var(--soft); border-radius: 10px; padding: 7px 10px">
            <span style="font-size: 12.5px; word-break: break-all">{{ f.name }}</span>
            <span class="muted small">{{ fmtSize(f.size) }}</span>
            <span class="spacer"></span>
            <button class="btn btn-sm btn-ghost" @click="removePicked(i)">移除</button>
          </div>
        </div>
      </div>
      <div>
        <div class="form-grid">
          <div class="field">
            <label>年份口径（可选）</label>
            <input v-model="form.year" class="input" placeholder="如 2024，留空自动识别" />
          </div>
          <div class="field">
            <label>版本号（可选）</label>
            <input v-model="form.version" class="input" placeholder="如 v2.0，留空自动识别" />
          </div>
          <div class="field full">
            <label>访问级别 access_level（仅元数据预留，本期不做过滤）</label>
            <select v-model="form.access_level" class="select">
              <option value="team">team · 团队使用</option>
              <option value="customer">customer · 客户可见（预留）</option>
            </select>
          </div>
        </div>
        <button class="btn btn-primary" style="width: 100%; margin-top: 12px" :disabled="!picked.length || uploading" @click="upload">
          {{ uploading ? '上传中…' : `上传并入库${picked.length ? `（${picked.length}）` : ''}` }}
        </button>
        <p class="small muted" style="margin: 10px 0 0">
          解析、切片、OCR、向量化全部真实执行；Embedding 失败会把文档标记为「失败」，不会假装入库成功。
        </p>
      </div>
    </div>

    <!-- 文档列表 -->
    <div class="card">
      <div class="card-pad row" style="border-bottom: 1px solid var(--line)">
        <div>
          <div class="card-title">知识库文档</div>
          <p class="card-sub">共 {{ docs.length }} 篇 · 删除会同步清理切片与向量索引</p>
        </div>
        <span class="spacer"></span>
        <button class="btn btn-sm" @click="load">刷新</button>
      </div>
      <div v-if="loading" class="empty">加载中…</div>
      <div v-else-if="!docs.length" class="empty">
        <div class="big">▤</div>
        还没有文档。上传一份业务资料试试，例如套餐资费表、问答手册或活动海报。
      </div>
      <div v-else>
        <div v-for="d in docs" :key="d.id" class="doc-row">
          <div class="doc-icon" :class="iconFor(d).cls">{{ iconFor(d).label }}</div>
          <div class="doc-main">
            <div class="row wrap" style="gap: 8px">
              <span class="doc-name">{{ d.filename }}</span>
              <span class="pill" :class="statusClass(d.status)">
                <span class="dot" :class="d.status === 'ready' ? 'ok' : d.status === 'failed' ? 'off' : 'warn'" style="margin-right: 0"></span>
                {{ statusLabel(d.status) }}
              </span>
              <span class="pill" v-if="d.year">{{ d.year }} 年</span>
              <span class="pill" v-if="d.version">{{ d.version }}</span>
              <span class="pill" v-if="d.access_level === 'team'">team</span>
            </div>
            <div class="doc-meta">
              <span>{{ fmtSize(d.size_bytes) }}</span>
              <span>· {{ (d.file_type || '').toUpperCase() }}</span>
              <span v-if="d.status === 'ready'">· {{ d.chunk_count }} 个切片</span>
              <span v-if="d.status === 'ready' && d.meta?.chunk_types">（<template v-for="(v, k) in d.meta.chunk_types" :key="k">{{ typeLabel(String(k)) }} {{ v }} </template>）</span>
              <span>· {{ d.upload_time?.replace('T', ' ').slice(5, 16) }}</span>
            </div>
            <div v-if="['uploaded', 'parsing', 'chunking', 'embedding'].includes(d.status)" class="progress">
              <div :style="{ width: Math.max(d.progress, 6) + '%' }"></div>
            </div>
            <div v-if="d.status === 'failed'" class="error-text">失败原因：{{ d.error }}</div>
            <div v-if="d.status === 'ready' && d.meta?.warnings?.length" class="small" style="color: var(--warn); margin-top: 6px">
              ⚠ {{ d.meta.warnings[0] }}
            </div>
          </div>
          <div class="doc-actions">
            <button class="btn btn-sm" :disabled="d.status !== 'ready'" @click="openChunks(d)">查看切片</button>
            <button v-if="d.status === 'failed'" class="btn btn-sm" @click="retry(d)">重试</button>
            <button class="btn btn-sm btn-danger" @click="remove(d)">删除</button>
          </div>
        </div>
      </div>
    </div>

    <!-- 切片抽屉 -->
    <div v-if="drawer.open" class="drawer-mask" @click.self="drawer.open = false">
      <div class="drawer">
        <div class="row" style="margin-bottom: 6px">
          <div>
            <div class="card-title">{{ drawer.doc?.filename }}</div>
            <p class="card-sub">{{ drawer.chunks.length }} 个切片 · 类型分布：问答对 / 表格 / OCR / 正文</p>
          </div>
          <span class="spacer"></span>
          <button class="btn btn-sm" @click="drawer.open = false">关闭</button>
        </div>
        <div v-if="drawer.loading" class="empty">加载中…</div>
        <div v-else-if="!drawer.chunks.length" class="empty">暂无切片</div>
        <div v-for="c in drawer.chunks" :key="c.id" class="chunk-card">
          <div class="chunk-head">
            <span class="muted small">#{{ c.seq }}</span>
            <span class="pill" :class="typeClass(c.type)">{{ typeLabel(c.type) }}</span>
            <span class="pill" v-if="c.page">第 {{ c.page }} 页</span>
            <span class="pill violet" v-if="c.ocr_conf != null">OCR 置信度 {{ c.ocr_conf }}</span>
            <span class="pill amber" v-if="c.meta?.low_confidence">低置信度，需人工核验</span>
            <span class="pill" v-if="c.dim">向量 {{ c.dim }} 维</span>
          </div>
          <div class="chunk-text">{{ c.text }}</div>
          <div v-if="c.type === 'ocr' && c.meta?.image_path" class="muted small" style="margin-top: 6px; word-break: break-all">
            图片来源：{{ c.meta.image_path }}{{ c.meta?.source ? `（${c.meta.source}）` : '' }}
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

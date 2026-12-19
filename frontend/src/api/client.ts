import type {
  AskResult, ChunkItem, DocumentItem, EvalStats, TestCase, TestResult,
} from '../types'

const BASE = '/api'

export class ApiError extends Error {
  status: number
  code?: string
  constructor(message: string, status: number, code?: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(BASE + path, init)
  const text = await resp.text()
  let data: any = null
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  if (!resp.ok) {
    const msg = (data && (data.message || data.detail)) || `请求失败（HTTP ${resp.status}）`
    throw new ApiError(typeof msg === 'string' ? msg : JSON.stringify(msg), resp.status, data?.code)
  }
  return data as T
}

const json = (method: string, body?: any): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: body === undefined ? undefined : JSON.stringify(body),
})

export const api = {
  health: () => request<any>('/health'),
  settingsStatus: () => request<any>('/settings/status'),

  ask: (question: string, sessionId?: string) => request<AskResult>('/chat/ask', json('POST', sessionId ? { question, session_id: sessionId } : { question })),

  listDocuments: () => request<{ documents: DocumentItem[] }>('/documents'),
  uploadDocuments: (files: File[], meta: { year?: string; version?: string; access_level?: string }) => {
    const fd = new FormData()
    files.forEach(f => fd.append('files', f))
    if (meta.year) fd.append('year', meta.year)
    if (meta.version) fd.append('version', meta.version)
    if (meta.access_level) fd.append('access_level', meta.access_level)
    return request<{ documents: any[] }>('/documents/upload', { method: 'POST', body: fd })
  },
  retryDocument: (id: string) => request<any>(`/documents/${id}/retry`, { method: 'POST' }),
  deleteDocument: (id: string) => request<any>(`/documents/${id}`, { method: 'DELETE' }),
  documentChunks: (id: string) => request<{ document: DocumentItem; chunks: ChunkItem[] }>(`/documents/${id}/chunks`),

  listCases: () => request<{ cases: TestCase[] }>('/eval/cases'),
  createCase: (payload: Partial<TestCase>) => request<TestCase>('/eval/cases', json('POST', payload)),
  updateCase: (id: string, payload: Partial<TestCase>) => request<TestCase>(`/eval/cases/${id}`, json('PUT', payload)),
  deleteCase: (id: string) => request<any>(`/eval/cases/${id}`, { method: 'DELETE' }),
  runCases: (caseIds?: string[]) => request<{ run_group: string; total: number; results: TestResult[]; message?: string }>('/eval/run', json('POST', { case_ids: caseIds ?? null })),
  listResults: (runGroup?: string) => request<{ results: TestResult[] }>(`/eval/results${runGroup ? `?run_group=${encodeURIComponent(runGroup)}` : ''}`),
  setVerdict: (rid: string, v: 'pass' | 'fail' | 'pending') => request<any>(`/eval/results/${rid}`, json('PATCH', { manual_verdict: v })),
  evalStats: () => request<EvalStats>('/eval/stats'),
}

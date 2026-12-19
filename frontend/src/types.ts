export interface Citation {
  evidence_id: string
  doc_id: string
  doc_name: string
  page: number
  section: string
  year: string
  version: string
  type: string
  snippet: string
  ocr_conf?: number | null
  low_confidence?: boolean
}

export interface Evidence {
  evidence_id: string
  chunk_id: string
  doc_id: string
  doc_name: string
  page: number
  section?: string
  type: string
  year: string
  version: string
  access_level?: string
  ocr_conf?: number | null
  question?: string
  text: string
  scores: { rrf?: number; bm25?: number; dense?: number; rerank?: number }
  injection_sanitized?: boolean
}

export interface Claim {
  text: string
  evidence_ids: string[]
}

export interface ConflictSource {
  evidence_id: string
  doc_name: string
  page?: number
  year?: string
  claim?: string
  snippet: string
  ocr_conf?: number | null
  image_path?: string
}

export interface Conflict {
  year?: string
  type?: string
  code?: string
  subject?: string
  note?: string
  stated_total?: number
  parts_sum?: number
  sources?: ConflictSource[]
  doc_id?: string
  doc_name?: string
  page?: number
  evidence_id?: string
  snippet?: string
}

export interface AskResult {
  question: string
  answer: string
  refused: boolean
  insufficient: boolean
  refusal_reason: string
  refusal_code?: string
  refusal_category?: string
  display_mode?: string
  session_id?: string
  turn_id?: number
  resolved_question?: string
  normalized_question?: string
  evidence_status?: string
  request_id?: string
  missing_facts?: string[]
  partial?: boolean
  needs_clarification?: boolean
  clarification_candidates?: string[]
  reference_resolution?: { is_reference?: boolean; reference_text?: string; resolved_entity?: string; confidence?: number; resolution_type?: string; resolved_question?: string; candidates?: string[] }
  intent?: string
  query_rewrites?: string[]
  sufficiency?: { sufficient?: boolean; terms?: string[]; covered?: string[]; missing?: string[]; rounds?: number }
  claims: Claim[]
  citations: Citation[]
  conflicts: Conflict[]
  evidence: Evidence[]
  retrieval_mode?: string
  warnings?: string[]
  attempts?: number
  latency_ms: number
  model?: string
  doc_injection?: string[]
}

export interface DocumentItem {
  id: string
  filename: string
  file_type: string
  size_bytes: number
  status: 'uploaded' | 'parsing' | 'chunking' | 'embedding' | 'ready' | 'failed' | string
  progress: number
  error: string
  year: string
  version: string
  source_status: string
  access_level: string
  upload_time: string
  chunk_count: number
  meta: Record<string, any>
}

export interface ChunkItem {
  id: string
  seq: number
  type: string
  question: string
  answer: string
  text: string
  page: number
  section: string
  ocr_conf: number | null
  dim: number
  meta: Record<string, any>
}

export interface TestCase {
  id: string
  category: string
  question: string
  standard_answer: string
  key_facts: string[]
  expect_refusal: number | boolean
  allow_evidence: string
  grading_rule: string
  expected_category?: string
  created_at: string
}

export interface TestResult {
  id: string
  case_id: string
  run_group: string
  question: string
  answer: string
  refused: number | boolean
  insufficient: number | boolean
  refusal_reason: string
  refusal_category?: string
  claims: Claim[]
  citations: Citation[]
  evidence: Evidence[]
  conflicts: Conflict[]
  latency_ms: number
  auto_verdict: string
  auto_note: string
  manual_verdict: 'pending' | 'pass' | 'fail'
  created_at: string
  case_category?: string
  expected_refusal?: boolean
}

export interface EvalStats {
  total: number
  auto_pass: number
  auto_fail: number
  manual_pass: number
  manual_fail: number
  manual_pending: number
  refused: number
  avg_latency_ms: number
  latest_run_group: string
}

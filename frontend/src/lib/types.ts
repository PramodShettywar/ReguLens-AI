export interface Doc {
  id: string;
  title: string;
  doc_type: string;
  category: string;
  reference_number: string | null;
  publication_date: string | null;
  effective_date: string | null;
  updated_date: string | null;
  applies_to: string | null;
  source_url: string | null;
  file_url: string | null;
  file_format: string;
  page_count: number | null;
  word_count: number;
  family_key: string;
  version_number: number;
  is_current: boolean;
  near_duplicate_of: string | null;
  retrieved_at: string;
}

export interface Passage {
  id: number;
  text: string;
  section: string;
  clause: string | null;
  page_start: number | null;
  page_end: number | null;
}

export interface DocDetail extends Doc {
  sha256: string;
  official_pdf_url: string | null;
  note: string | null;
  last_checked_at: string;
  versions: Doc[];
  passages: Passage[];
}

export interface Count {
  name: string;
  count: number;
}

export interface IngestionRun {
  id: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  counts: Record<string, number>;
  items: { url: string; family: string; status: string; title?: string; error?: string }[];
}

export interface Dashboard {
  totals: {
    documents: number;
    current: number;
    passages: number;
    pages: number;
    version_pairs: number;
    questions: number;
  };
  by_category: Count[];
  passages_by_category: Count[];
  by_type: Count[];
  by_year: Count[];
  recent: Doc[];
  changes: { family_key: string; old: Doc; new: Doc }[];
  last_ingestion: IngestionRun | null;
}

export interface Hit extends Omit<Passage, "id"> {
  chunk_id: number;
  document_id: string;
  score: number;
  title: string;
  doc_type: string;
  category: string;
  reference_number: string | null;
  publication_date: string | null;
  source_url: string | null;
  is_current: boolean;
}

export interface Citation extends Hit {
  id: string;
  link: string | null;
  effective_date: string | null;
  version_number: number;
}

export interface Claim {
  text: string;
  kind: "answer" | "requirement";
  citations: string[];
  method: "llm" | "extract" | "rules";
  support?: string;
}

export interface TraceStep {
  agent: string;
  duration_ms: number;
  attempts: number;
  summary: string;
  status: "ok" | "error";
  llm_fallback: boolean;
}

interface RunMeta {
  mode: string;
  generated_by_llm: boolean;
  disclaimer: string;
  warnings: string[];
  caveats: string[];
  run_id: string;
  trace: TraceStep[];
  duration_ms: number;
}

export interface Answer extends RunMeta {
  status: "answered" | "insufficient_evidence" | "error";
  error?: string;
  question: string;
  answer: string;
  claims: Claim[];
  citations: Citation[];
  related?: Citation[];
  follow_ups: string[];
  comparison?: Comparison;
  conversation_id?: string;
  message_id?: number;
}

export interface Clause {
  label: string | null;
  section: string;
  text: string;
  page: number | null;
}

export interface Change {
  id: string;
  type: "added" | "deleted" | "modified";
  old: Clause | null;
  new: Clause | null;
  diff: { op: "equal" | "insert" | "delete"; text: string }[];
  signals: string[];
  functions: string[];
}

export interface Comparison {
  old_document: Doc;
  new_document: Doc;
  counts: Record<"added" | "deleted" | "modified" | "unchanged" | "renumbered", number>;
  impacted_functions: { name: string; changes: number }[];
  changes: Change[];
}

export interface ChangeResult extends RunMeta {
  analysis_id: string;
  answer: string;
  comparison: Comparison;
  interpretation: { generated_by_llm: boolean; claims: Claim[] };
}

export type Classification =
  | "Potentially compliant"
  | "Potential gap"
  | "Needs human review"
  | "Insufficient evidence";

export interface Finding {
  kind: "statement" | "omission";
  statement: string;
  section: string;
  classification: Classification;
  explanation: string;
  provision: string;
  citations: string[];
  similarity: number;
  review: string;
  method: "llm" | "rules";
  functions: string[];
}

export interface ComplianceResult extends RunMeta {
  analysis_id: string;
  status: string;
  policy: { title: string };
  topics: string[];
  counts: Record<Classification, number>;
  findings: Finding[];
  citations: Citation[];
  security_flags: string[];
}

export interface ReportRow {
  id: string;
  kind: string;
  title: string;
  format: "pdf" | "csv";
  size_bytes: number;
  created_at: string;
}

export interface AppSettings {
  user: { name: string; role: string };
  llm: { provider: string; model: string; label: string };
  providers: { provider: string; default_model: string; configured: boolean; needs_key: boolean }[];
  retrieval: {
    mode: "hybrid" | "dense" | "keyword";
    top_k: number;
    candidates: number;
    dense_weight: number;
    rerank: boolean;
    max_per_document: number;
  };
  embedding_model: string;
  reranker: { active: string; error: string | null };
}

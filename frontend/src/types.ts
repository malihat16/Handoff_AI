export type Status = 'pending' | 'running' | 'awaiting_approval' | 'completed' | 'failed' | 'rejected';
export type StepState = 'done' | 'running' | 'pending' | 'waiting' | 'failed' | 'rejected';

export interface TimelineStep {
  name: string;
  status: StepState;
  ms: number | null;
  retries: number;
}

export interface Headline {
  kind: 'invoice' | 'email' | null;
  title: string;
  subtitle: string;
  amount: string | null;
  intent?: string;
  priority?: string;
}

export interface Run {
  id: number;
  workflow: string;
  source: string;
  status: Status;
  error: string | null;
  blocked: 'duplicate' | null;
  approval_reason: string | null;
  approved_by: string | null;
  decision_comment: string | null;
  attempts: number;
  duration_ms: number;
  created_at: string;
  finished_at: string | null;
  preview: string;
  headline: Headline;
  timeline: TimelineStep[];
}

export interface Classification {
  intent: string;
  priority: string;
  summary: string;
  sender_name: string | null;
  sender_email: string | null;
  company: string | null;
  confidence: number;
  provider: string;
  fallback_reason?: string;
}

export interface InvoiceData {
  vendor: string | null;
  invoice_number: string | null;
  issue_date: string | null;
  due_date: string | null;
  currency: string | null;
  subtotal: number | null;
  tax: number | null;
  total: number | null;
  confidence: number;
  provider: string;
  fallback_reason?: string;
  grounding_failed?: boolean;
}

export interface LogEntry {
  ts: string;
  level: 'info' | 'warning' | 'error';
  step: string | null;
  message: string;
}

export type EvidenceStatus = 'found' | 'supported' | 'inferred' | 'not_found' | 'missing';

export interface EvidenceField {
  key: string;
  label: string;
  value: string | null;
  status: EvidenceStatus;
  note: string | null;
  /** [start, end) offsets into the run's input_text, in UTF-16 units. */
  spans: [number, number][];
}

export interface EvidenceCheck {
  name: string;
  ok: boolean;
  note: string;
}

export interface Evidence {
  kind: 'invoice' | 'email';
  fields: EvidenceField[];
  counts: Record<EvidenceStatus, number>;
  checks: EvidenceCheck[];
}

export interface RunDetail extends Run {
  input_text: string;
  data: { classification?: Classification; invoice?: InvoiceData };
  evidence?: Evidence | null;
  next_step: number;
  logs: LogEntry[];
}

export interface DayStat {
  date: string;
  runs: number;
  completed: number;
  failed: number;
  hours_saved: number;
}

export interface WorkflowStat {
  runs: number;
  completed: number;
  failed: number;
  blocked: number;
  awaiting_approval: number;
  hours_saved: number;
}

export interface Stats {
  totals: {
    runs: number;
    completed: number;
    failed: number;
    blocked: number;
    decided_by_person: number;
    awaiting_approval: number;
    rejected: number;
    success_rate: number | null;
    avg_duration_ms: number;
    hours_saved: number;
  };
  by_workflow: Record<string, WorkflowStat>;
  last_7_days: DayStat[];
}

export interface WorkflowInfo {
  name: string;
  description: string;
  trigger: string | null;
  minutes_saved: number;
  steps: string[];
}

export interface DemoInfo {
  enabled: boolean;
  reset_hours: number;
  max_input_chars: number | null;
  ai_calls_left: number | null;
}

export interface Health {
  status: string;
  llm: string;
  auth_required: boolean;
  workflows: string[];
  demo?: DemoInfo;
}

export interface DailyReport {
  date: string;
  runs: number;
  by_status: Record<string, number>;
  hours_saved: number;
  tasks_created: number;
  invoices_processed: number;
  invoice_totals: Record<string, number>;
  needs_attention: { run_id: number; workflow: string; status: string; detail: string | null }[];
  markdown: string;
}

export interface RunResult {
  duplicate: boolean;
  run: Run;
}

export interface SeedResult {
  submitted: number;
  new: number;
  duplicates: number;
}

export interface Contact {
  id: number;
  email: string;
  name: string | null;
  company: string | null;
  last_intent: string | null;
  interactions: number;
  last_seen: string;
}

export interface TaskRow {
  id: number;
  run_id: number;
  title: string;
  priority: string;
  status: string;
  created_at: string;
}

export interface InvoiceRow {
  id: number;
  run_id: number;
  vendor: string;
  invoice_number: string;
  currency: string;
  total: number;
  due_date: string | null;
  status: string;
  approved_by: string | null;
}

export interface NotificationRow {
  id: number;
  run_id: number | null;
  channel: string;
  message: string;
  created_at: string;
}

export type RecordKind = 'contacts' | 'tasks' | 'invoices' | 'notifications';

export interface RuleCondition {
  index: number;
  kind: 'above' | 'below' | 'one_of' | 'other';
  field: string;
  label: string;
  enabled: boolean;
  value?: number | string[];
  options?: string[];
  min?: number;
  max?: number;
  step?: number;
  hint?: string;
}

export interface WorkflowRules {
  workflow: string;
  description: string;
  minutes_saved: number;
  reason: string;
  editable: boolean;
  conditions: RuleCondition[];
  customised: boolean;
  updated_at: string | null;
  updated_by: string | null;
}

export interface RulesResponse {
  workflows: WorkflowRules[];
  intents: string[];
}

export interface RulesEdit {
  minutes_saved: number;
  reason: string;
  conditions: { index: number; enabled: boolean; value?: number | string[] }[];
  updated_by?: string;
}

export interface MailEvent {
  at: string;
  subject: string;
  from: string;
  outcome: string;
  ok: boolean;
}

export interface MailboxStatus {
  configured: boolean;
  host: string | null;
  user: string | null;
  folder: string;
  poll_seconds: number;
  lookback_days: number;
  last_checked: string | null;
  last_error: string | null;
  imported_total: number;
  recent: MailEvent[];
}

export interface MailboxPoll {
  result: { seen: number; runs: number; duplicates: number; skipped: number };
  status: MailboxStatus;
}

// ---------------------------------------------------------------- AI evaluation
export type EvalOutcome = 'stopped' | 'review' | 'auto';
export type EvalValue = string | number | null;

export interface EvalCaseResult {
  id: string;
  workflow: string;
  tags: string[];
  expected: Record<string, EvalValue>;
  output: Record<string, EvalValue> | null;
  confidence: number | null;
  fields: Record<string, boolean>;
  all_correct: boolean;
  key_correct: boolean;
  outcome: EvalOutcome;
  reason: string | null;
  silent_error: boolean;
  not_in_document: string[];
  fallback: boolean;
  error: string | null;
  ms: number;
}

export interface EvalField {
  key: string;
  label: string;
  key_field: boolean;
  n: number;
  correct: number;
  accuracy: number | null;
}

export interface EvalConfusion {
  expected: string[];
  predicted: string[];
  matrix: number[][];
  classes: { label: string; support: number; precision: number | null; recall: number | null; f1: number | null }[];
  macro_f1: number | null;
}

export interface EvalWorkflow {
  n: number;
  fields: EvalField[];
  key_fields: string[];
  key_correct: number;
  key_accuracy: number | null;
  all_correct: number;
  routing: Record<EvalOutcome, { right: number; wrong: number }>;
  silent_errors: string[];
  confidence: { right: number | null; wrong: number | null };
  calibration: { label: string; n: number; right: number; accuracy: number | null }[];
  confusion: { intent: EvalConfusion; priority: EvalConfusion } | null;
}

export interface EvalEngine {
  engine: string;
  label: string;
  dataset_hash: string;
  generated_at: string;
  cases: number;
  workflows: Record<string, EvalWorkflow>;
  overall: { key_correct: number; key_accuracy: number | null; silent_errors: number; wrong: number };
  evidence: { wrong_values: number; not_in_document: number; read_wrongly: number };
  tags: Record<string, { n: number; right: number }>;
  fallbacks: number;
  mean_ms: number | null;
  results: EvalCaseResult[];
  stale?: boolean;
}

export interface EvalReport {
  dataset: {
    hash: string;
    counts: Record<string, number>;
    guidelines: Record<string, string>;
    cases: { id: string; workflow: string; tags: string[]; expected: Record<string, EvalValue>; text: string }[];
  };
  engines: EvalEngine[];
  claude_configured: boolean;
}

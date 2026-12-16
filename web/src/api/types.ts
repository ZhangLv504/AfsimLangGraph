// 与 afsim_lg/web/schemas.py 一一对应的前端契约类型。
// 只描述对外字段，不复制后端内部结构。

export type Mode = 'laydown' | 'tactic'
export type OutputFormat = 'single' | 'blueprint'
export type Side = 'red' | 'blue' | 'green' | 'white'

export interface DocumentFields {
  title: string
  description: string
  tags: string[]
  notes: string
}

export interface RunRef {
  scenario_id: number
  run_id: string
}

export interface RunOrigin extends RunRef {
  input_hash: string
}

export type CopySource = RunOrigin | { document_id: string; revision_id: string }

export interface RunPreview extends RunRef {
  title: string
  tags: string[]
  requirement_text: string | null
  origin: RunOrigin | null
  blocked_reason: string | null
}

export interface LinkedRun {
  revision_id: string
  revision_no: number
  scenario_id: number | null
  run_id: string
  status: string
  deliverable: boolean
  linked_at: string
}

export interface RevisionSource {
  revision_id: string
  revision_no: number
  created_at: string
  author: string
  restored_from_id: string | null
}

export interface Revision extends RevisionSource {
  document_id: string
  parent_revision_id: string | null
  schema_version: 1
  snapshot: DocumentFields & { requirement_text: string | null; origin?: RunOrigin | null }
  content_hash: string
}

export interface RevisionDiff {
  document_id: string
  from_revision: RevisionSource
  to_revision: RevisionSource
  changes: Array<{
    field: keyof DocumentFields | 'requirement_text'
    before: string | string[] | null
    after: string | string[] | null
  }>
}

export interface ScenarioSummary {
  id: number
  run_id: string
  title: string
  chain: string
  format?: string
  mode: string
  status: string
  deliverable?: boolean
  behavior_layer?: string
  duration_sec: number
  platform_count: number
  mission_ok: boolean
  is_favorite: boolean
  tags: string[]
  created_at: string | null
  updated_at: string | null
}

export interface Waypoint {
  lat: number
  lon: number
  alt_m: number
  speed_kts?: number
}

export interface PlatformEquipment {
  family: string
  variant?: string | null
  slot?: string | null
  params?: Record<string, unknown>
}

export interface DeviceProperty {
  name: string
  value: string
}

export interface PlatformDevice {
  slot: string
  kind: string
  type: string
  base_type: string
  properties: DeviceProperty[]
}

export interface Platform {
  name: string
  side: string
  domain: string
  role: string
  model: string
  model_label?: string | null
  asset_key: string
  icon_key: string
  count: number
  lat: number | null
  lon: number | null
  alt_m: number | null
  heading_deg: number | null
  equipment: Array<PlatformEquipment | string>
  devices: PlatformDevice[]
  devices_by_instance?: Record<string, PlatformDevice[]>
  route: {
    waypoints?: Waypoint[]
    wave_count?: number
    wave_start_sec?: number
    wave_interval_sec?: number
    spacing_km?: number
  }
  orbit: Record<string, unknown> | null
}

export interface CheckItem {
  name: string
  ok: boolean
  severity: string
  detail: string
}

export interface ScenarioDetail extends ScenarioSummary {
  requirement_text: string
  run_dir: string
  attempts: number
  laydown: Record<string, unknown> | null
  manifest: Record<string, unknown> | null
  platforms: Platform[]
  checks: CheckItem[]
  event_counts: Record<string, number>
}

export interface ScenarioList {
  items: ScenarioSummary[]
  total: number
  limit: number
  offset: number
}

export interface ScenarioTag {
  tag: string
  count: number
}

export interface ScenarioTagList {
  items: ScenarioTag[]
}

export interface ScenarioTemplate {
  id: string
  name: string
  requirement: string
  mode: Mode
  format: OutputFormat
  created_at: string
  updated_at: string
}

export interface ScenarioTemplateCreate {
  name: string
  requirement: string
  mode: Mode
  format: OutputFormat
}

export interface EventItem {
  id: number
  sim_time_sec: number
  event_type: string
  actor: string
  target: string
  side: string
  lat: number | null
  lon: number | null
  alt_m: number | null
  payload: Record<string, unknown>
}

export interface EventList {
  items: EventItem[]
  total: number
  limit: number
  offset: number
}

export interface Artifact {
  name: string
  size: number
  mtime: string | null
}

export interface SyncResult {
  scanned: number
  imported: number
  skipped: number
  failed: number
  errors: string[]
}

export interface TaskCreated {
  task_id: string
  run_id: string
  stage: string
}

export type SaveStatus = 'saved' | 'disabled' | 'failed'

interface TaskResultFields {
  result_status?: string | null
  deliverable?: boolean | null
  save_status?: SaveStatus | null
  db_saved?: boolean
}

export interface TaskEvent extends TaskResultFields {
  task_id: string
  stage: string
  progress: number
  message: string
  run_id: string | null
  scenario_id: number | null
  error: string | null
  timestamp: string
}

export interface TaskSnapshot extends TaskResultFields {
  task_id: string
  requirement: string
  chain: string
  mode: string
  run_id: string
  format?: string
  fallback_to_laydown?: boolean
  stage: string
  progress: number
  message: string
  error: string | null
  scenario_id: number | null
  db_saved: boolean
  finished: boolean
  created_at: string
}

export interface CesiumConfig {
  ion_token: string
  ion_enabled: boolean
  epoch: string
  fallback: string
  camera: { lon: number; lat: number; height: number }
  layers: Array<{ key: string; label: string; default: boolean }>
}

export interface CatalogMeta {
  chains: Array<{ key: string; label: string }>
  formats?: Array<{ key: string; label: string }>
  statuses: Array<{ key: string; label: string; color: string }>
  sides: Array<{ key: string; label: string; color: string }>
  modes: Record<string, string>
  counts: Record<string, number>
  asset_summary: string
  tier3: Array<Record<string, unknown>>
  icon_categories: string[]
  side_colors: Record<string, string>
  event_colors: Record<string, string>
}

export interface HealthCheck {
  ok: boolean
  detail: string
}

export interface Health {
  status: string
  checks: Record<string, HealthCheck>
  version: string
}

export type EnvCheckStatus = 'ok' | 'warn' | 'fail'

export interface EnvCheckItem {
  key: string
  label: string
  status: EnvCheckStatus
  summary: string
  detail: string
  advice: string
  data: Record<string, unknown>
}

export interface EnvConfigSummary {
  project_root: string
  python_executable: string
  python_version: string
  afsim_home: string
  afsim_bin: string
  mission_exe: string
  ollama_host: string
  model_backend: string
  llm_model: string
  behavior_llm_model: string
  embed_model: string
  rag_backend: string
  corpus_root: string
  references_root: string | null
  rag_dir: string
  chroma_dir: string
  corpus_collection: string
  workspace_root: string
  runs_dir: string
  web_dist: string
  web_max_workers: number
  db_host: string
  db_port: number
  db_name: string
  db_user: string
  db_configured: boolean
  cesium_token_configured: boolean
}

export interface EnvDiagnostics {
  generated_at: string
  status: EnvCheckStatus
  summary: string
  version: string
  checks: EnvCheckItem[]
  config: EnvConfigSummary
}

export interface GeneratePayload {
  requirement: string
  mode: Mode
  format: OutputFormat
  fallback_to_laydown?: boolean
  customer_override?: string | null
}

export interface PreviewUnit {
  side: string | null
  side_label: string
  role_key: string
  role_label: string
  count: number | null
  model_word: string | null
  quote: string
}

export interface PreviewMarker {
  severity: string
  kind: string
  code: string
  title: string
  detail: string
  quote: string
}

export interface PreviewCapability {
  status: string
  category: string
  blocking: string
  text: string
  reason: string
}

export interface PreviewSummary {
  unit_count: number
  declared_count: number
  side_count: number
  duration_sec: number | null
  duration_is_default: boolean
  blocking: string
  unsupported: number
  approximated: number
  has_conflicts: boolean
}

export interface RequirementPreview {
  requirement: string
  units: PreviewUnit[]
  markers: PreviewMarker[]
  capabilities: PreviewCapability[]
  summary: PreviewSummary
}

export interface BaselineGroupKey {
  code_commit: string
  config_digest: string
  model_id: string
  dataset_version: string
}

export interface LatencyStats {
  samples: number
  missing: number
  min_ms: number | null
  p50_ms: number | null
  p95_ms: number | null
  p99_ms: number | null
  max_ms: number | null
  display: string
}

export interface LatencySlice {
  startup_kind: string
  concurrency: number | null
  queue_ms: LatencyStats
  exec_ms: LatencyStats
  save_ms: LatencyStats
}

export interface RatioMetric {
  numerator: number
  denominator: number
  failed: number
  missing: number
  rate: number | null
  display: string
}

export interface DeliverableBreakdown {
  complete_reports: number
  deliverable_true: number
  deliverable_false: number
  deliverable_unknown: number
  passed: number
  degraded: number
  approximated: number
  failed: number
  unsupported: number
  unknown: number
  rate: number | null
  display: string
}

export interface DbSaveMetrics {
  attempted: number
  saved: number
  failed: number
  disabled: number
  unknown: number
  retried: number
  failure_rate: number | null
  display: string
}

export interface DuplicateRunConflictItem {
  run_id: string
  task_ids: string[]
  count: number
}

export interface DuplicateRunMetrics {
  conflict_count: number
  checked_runs: number
  samples: DuplicateRunConflictItem[]
}

export interface LegacyFixtureFailure {
  fixture_name: string
  reason: string
}

export interface LegacyCompatMetrics {
  supported_total: number
  readable_count: number
  failed_count: number
  missing_count: number
  rate: number | null
  display: string
  failures: LegacyFixtureFailure[]
}

export interface MetricsGroupSnapshot {
  group: BaselineGroupKey
  total_runs: number
  finished_expected_runs: number
  missing_timing_runs: number
  queue_ms: LatencyStats
  exec_ms: LatencyStats
  save_ms: LatencyStats
  latency_slices: LatencySlice[]
  complete_report_rate: RatioMetric
  deliverable: DeliverableBreakdown
  db_save: DbSaveMetrics
  duplicate_conflicts: DuplicateRunMetrics
}

export interface MetricsBaseline {
  schema_version: number
  generated_at: string
  measurement_notice: string
  db_available: boolean
  db_message: string
  overall: MetricsGroupSnapshot
  groups: MetricsGroupSnapshot[]
  legacy_compat: LegacyCompatMetrics
}

export interface ModelCallItem {
  stage: string
  model: string
  ok: boolean
  elapsed_sec: number | null
  error_category: string
  truncated: boolean
}

export interface ModelCallStageSummary {
  stage: string
  calls: number
  failed: number
  elapsed_sec: number
}

export interface ModelCallsDiagnostics {
  available: boolean
  total_calls: number
  failed_calls: number
  total_elapsed_sec: number
  models: string[]
  by_stage: ModelCallStageSummary[]
  calls: ModelCallItem[]
}

export interface RunTimingDiagnostics {
  queue_ms: number | null
  exec_ms: number | null
  save_ms: number | null
  startup_kind: string
  concurrency: number | null
}

export interface RunDiagnostics {
  run_id: string
  task_id: string | null
  scenario_id: number | null
  execution_stage: string
  result_status: string | null
  deliverable: boolean | null
  save_status: string | null
  summary_text: string
  manifest_state: string
  manifest_version: number | null
  error_code: string | null
  fail_reason: string
  parse_error: string
  mode: string | null
  format: string | null
  behavior_layer: string | null
  degradations: string[]
  default_fallbacks: string[]
  checks_total: number
  checks_passed: number
  checks_failed: number
  checks_warnings: number
  issues: Array<Record<string, unknown>>
  model_calls: ModelCallsDiagnostics
  timing: RunTimingDiagnostics
  has_temp_files: boolean
  temp_files: string[]
  recovery_classification: string | null
  recovery_diagnostic: string
  available_actions: string[]
  group: BaselineGroupKey | null
}

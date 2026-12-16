// REST + SSE 客户端。开发期走 Vite 代理，生产期同源，因此 BASE 默认为空。

import { parseDownloadFilename } from '@/utils/runPackage'
import type {
  Artifact,
  CatalogMeta,
  CesiumConfig,
  CopySource,
  DocumentFields,
  EnvDiagnostics,
  EventList,
  GeneratePayload,
  Health,
  LinkedRun,
  MetricsBaseline,
  RequirementPreview,
  Revision,
  RevisionDiff,
  RunDiagnostics,
  RunPreview,
  RunRef,
  ScenarioDetail,
  ScenarioList,
  ScenarioSummary,
  ScenarioTagList,
  ScenarioTemplate,
  ScenarioTemplateCreate,
  SyncResult,
  TaskCreated,
  TaskEvent,
  TaskSnapshot,
} from './types'

const BASE = import.meta.env.VITE_API_BASE ?? ''

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string, readonly detail?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

type Query = Record<string, string | number | boolean | null | undefined>

function withQuery(path: string, query?: Query): string {
  if (!query) return `${BASE}${path}`
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue
    params.set(key, String(value))
  }
  const text = params.toString()
  return text ? `${BASE}${path}?${text}` : `${BASE}${path}`
}

async function readError(response: Response): Promise<ApiError> {
  let detail = `${response.status} ${response.statusText}`
  let payload: unknown
  try {
    const data = await response.json()
    payload = data?.detail
    if (typeof data?.detail === 'string') detail = data.detail
    else if (typeof data?.detail?.message === 'string') detail = data.detail.message
    else if (data?.detail) detail = JSON.stringify(data.detail)
  } catch {
    /* 非 JSON 错误体保持状态码文案 */
  }
  return new ApiError(response.status, detail, payload)
}

async function request<T>(
  path: string,
  options: RequestInit & { query?: Query } = {},
): Promise<T> {
  const { query, ...init } = options
  const response = await fetch(withQuery(path, query), {
    ...(path.startsWith('/api/documents') ? { signal: AbortSignal.timeout(15000) } : {}),
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init.headers ?? {}),
    },
  })
  if (!response.ok) throw await readError(response)
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

async function requestBlob(path: string): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`${BASE}${path}`)
  if (!response.ok) throw await readError(response)
  return {
    blob: await response.blob(),
    filename: parseDownloadFilename(response.headers.get('Content-Disposition')),
  }
}

const documents = '/api/documents'
export const documentApi = {
  list: (offset: number, limit: number) =>
    request<Revision[]>(documents, { query: { offset, limit } }),
  head: (id: string) => request<Revision>(`${documents}/${id}`),
  history: (id: string, offset: number, limit: number) =>
    request<Revision[]>(`${documents}/${id}/revisions`, { query: { offset, limit } }),
  compare: (id: string, from: string, to: string) =>
    request<RevisionDiff>(`${documents}/${id}/diff`, { query: { from, to } }),
  preview: (id: number) => request<RunPreview>(`${documents}/sources/${id}`),
  runs: (id: string, offset: number, limit: number) =>
    request<LinkedRun[]>(`${documents}/${id}/runs`, { query: { offset, limit } }),
  link: (row: Revision, run: RunRef) =>
    request<LinkedRun>(`${documents}/${row.document_id}/revisions/${row.revision_id}/runs`, {
      method: 'POST', body: JSON.stringify(run),
    }),
  save: (operation_id: string, fields: DocumentFields, base: Revision | null, source?: CopySource) =>
    request<Revision>(base ? `${documents}/${base.document_id}/revisions` : documents, {
      method: 'POST',
      body: JSON.stringify({ operation_id, fields, base_revision_id: base?.revision_id, source: base ? undefined : source }),
    }),
  restore: (operation_id: string, base: Revision, source_revision_id: string) =>
    request<Revision>(`${documents}/${base.document_id}/restore`, {
      method: 'POST',
      body: JSON.stringify({ operation_id, base_revision_id: base.revision_id, source_revision_id }),
    }),
}

export const api = {
  health: () => request<Health>('/api/health'),
  envDiagnostics: () => request<EnvDiagnostics>('/api/config/diagnostics'),
  cesiumConfig: () => request<CesiumConfig>('/api/config/cesium'),
  catalog: () => request<CatalogMeta>('/api/catalog/meta'),

  listScenarios: (query: Query) => request<ScenarioList>('/api/scenarios', { query }),
  listScenarioTags: () => request<ScenarioTagList>('/api/scenarios/tags'),
  listTemplates: () => request<ScenarioTemplate[]>('/api/templates'),
  saveTemplate: (body: ScenarioTemplateCreate) =>
    request<ScenarioTemplate>('/api/templates', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  deleteTemplate: (id: string) =>
    request<{ deleted: boolean; id: string }>(`/api/templates/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
  getScenario: (id: number) => request<ScenarioDetail>(`/api/scenarios/${id}`),
  patchScenario: (
    id: number,
    body: { title?: string; is_favorite?: boolean; tags?: string },
  ) =>
    request<ScenarioSummary>(`/api/scenarios/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  deleteScenario: (id: number, deleteFiles = false) =>
    request<{ deleted: boolean; files_deleted: boolean }>(`/api/scenarios/${id}`, {
      method: 'DELETE',
      query: { delete_files: deleteFiles },
    }),
  syncWorkspace: (body: { limit?: number; force?: boolean } = {}) =>
    request<SyncResult>('/api/scenarios/sync-workspace', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  czml: (
    id: number,
    options: {
      include_events?: boolean
      include_envelopes?: boolean
      include_topology?: boolean
      include_orbits?: boolean
    } = {},
  ) => request<unknown[]>(`/api/scenarios/${id}/czml`, { query: options }),
  events: (id: number, query: Query = {}) =>
    request<EventList>(`/api/scenarios/${id}/events`, { query }),
  artifacts: (id: number) => request<Artifact[]>(`/api/scenarios/${id}/artifacts`),
  artifactText: async (id: number, name: string): Promise<string> => {
    const response = await fetch(
      `${BASE}/api/scenarios/${id}/artifacts/${encodeURIComponent(name)}`,
    )
    if (!response.ok) throw new ApiError(response.status, await response.text())
    return response.text()
  },
  downloadPackage: (id: number) => requestBlob(`/api/scenarios/${id}/package`),

  generate: (body: GeneratePayload) =>
    request<TaskCreated>('/api/scenarios/generate', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  previewRequirement: (requirement: string) =>
    request<RequirementPreview>('/api/scenarios/preview', {
      method: 'POST',
      body: JSON.stringify({ requirement }),
    }),
  task: (taskId: string) => request<TaskSnapshot>(`/api/tasks/${taskId}`),
  metricsBaseline: (query: Query = {}) =>
    request<MetricsBaseline>('/api/metrics/baseline', { query }),
  runDiagnostics: (runId: string) =>
    request<RunDiagnostics>(`/api/runs/${encodeURIComponent(runId)}/diagnostics`),
  scenarioDiagnostics: (id: number) =>
    request<RunDiagnostics>(`/api/scenarios/${id}/diagnostics`),
}

export interface TaskStreamHandlers {
  onEvent: (event: TaskEvent) => void
  onError?: (message: string) => void
  onClose?: () => void
}

/** 订阅任务进度；返回取消函数。EventSource 断线会自动重连，终态后主动关闭。 */
export function openTaskStream(
  taskId: string,
  handlers: TaskStreamHandlers,
  since = 0,
): () => void {
  const source = new EventSource(`${BASE}/api/tasks/${taskId}/stream?since=${since}`)
  let closed = false

  const close = () => {
    if (closed) return
    closed = true
    source.close()
    handlers.onClose?.()
  }

  source.onmessage = (message) => {
    try {
      const event = JSON.parse(message.data) as TaskEvent
      handlers.onEvent(event)
      if (event.stage === 'done' || event.stage === 'error') close()
    } catch (error) {
      handlers.onError?.(String(error))
    }
  }
  source.onerror = () => {
    // 服务端在终态后主动结束连接，此时的 error 是正常关闭
    if (closed) return
    handlers.onError?.('SSE 连接中断，已回退为轮询')
    close()
  }
  return close
}

/** 控制点版次与绘图归档领域接口，前缀 /api/geodetic。 */
import { request } from './client'

export type PointVersion = {
  code: string
  version_no: number
  east: number
  north: number
  elevation: number
  effective_edition: number
  basis: string
  source_doc: string
  handover_id: number | null
  created_at: string
}

export type FramePoint = {
  point_code: string
  east: number
  north: number
  elevation: number
}

export type RedrawNotice = {
  id?: number
  errata_id: number
  created_edition: number
  reason: string
  delta?: { point_code: string; axis: string; delta: number }
  created_at?: string
}

export type DrawingRow = {
  id: number
  archive_no: string
  title: string
  scale: string
  basis_edition: number
  handover_id: number | null
  frame: FramePoint[]
  status: string
  publishable: boolean
  rejection_reason: string
  accepted_at: string | null
  created_at: string
  redraw_notices: RedrawNotice[]
}

export type OffsetReport = {
  archive_no: string
  title: string
  scale: string
  status: string
  publishable: boolean
  accepted_at: string | null
  basis_edition: number
  current_edition: number
  frame_basis: string
  points: {
    point_code: string
    basis_version_no: number
    current_version_no: number
    east_delta: number
    north_delta: number
    elevation_delta: number
    old: { east: number; north: number; elevation: number }
    current: { east: number; north: number; elevation: number }
  }[]
  redraw_notices: RedrawNotice[]
}

async function readError(response: Response): Promise<Error> {
  let detail = `接口返回 ${response.status}`
  try {
    const body = await response.json()
    if (typeof body.detail === 'object' && body.detail?.reason) {
      detail = body.detail.reason
    } else if (typeof body.detail === 'string') {
      detail = body.detail
    }
  } catch {
    /* 保留默认提示 */
  }
  return new Error(detail)
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw await readError(response)
  return (await response.json()) as T
}

async function postJson<T>(path: string, payload: unknown): Promise<T> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw await readError(response)
  return (await response.json()) as T
}

export const geodeticApi = {
  state: () => getJson<{ current_edition: number; points: { code: string; name: string }[]; drawings_total: number; redraw_queue_size: number }>('/api/geodetic/state'),
  pointVersions: (code: string) => getJson<PointVersion[]>(`/api/geodetic/points/${encodeURIComponent(code)}/versions`),
  handovers: () => getJson<Record<string, unknown>[]>('/api/geodetic/handovers'),
  createHandover: (payload: unknown) => postJson<Record<string, unknown>>('/api/geodetic/handovers', payload),
  errata: () => getJson<Record<string, unknown>[]>('/api/geodetic/errata'),
  createErrata: (payload: unknown) => postJson<Record<string, unknown>>('/api/geodetic/errata', payload),
  drawings: () => getJson<DrawingRow[]>('/api/geodetic/drawings'),
  redrawQueue: () => getJson<Record<string, unknown>[]>('/api/geodetic/drawings/redraw-queue'),
  offsets: (archiveNo: string) => getJson<OffsetReport>(`/api/geodetic/drawings/${encodeURIComponent(archiveNo)}/offsets`),
  submitDrawing: (payload: unknown) => postJson<Record<string, unknown>>('/api/geodetic/drawings', payload),
  events: () => getJson<Record<string, unknown>[]>('/api/geodetic/events'),
  armCrash: (requestId: string | null) =>
    postJson<Record<string, unknown>>(
      `/api/geodetic/test/crash-after-commit${requestId ? `?request_id=${encodeURIComponent(requestId)}` : ''}`,
      {},
    ),
}

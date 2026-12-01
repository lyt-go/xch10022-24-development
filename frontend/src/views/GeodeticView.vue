<template>
  <section class="page geo-page">
    <header class="page-head">
      <div>
        <h2>控制点版次与绘图归档</h2>
        <p class="page-desc">
          控制点坐标按全局版次持久化，勘误凭请求号幂等应用；图框必须落在同一版次且逐点坐标一致，
          旧受理图件保留受理结果并按新点位补图重绘，重启后全部状态可恢复、可复算。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" @click="reloadAll">刷新数据</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">当前控制点版次</span>
        <strong class="stat-value">第 {{ state.current_edition }} 版</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">归档图件总数</span>
        <strong class="stat-value">{{ state.drawings_total }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待重绘旧受理</span>
        <strong class="stat-value">{{ state.redraw_queue_size }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">勘误登记条数</span>
        <strong class="stat-value">{{ errataRows.length }}</strong>
      </article>
    </div>

    <p v-if="message" :class="messageError ? 'error-text' : 'ok-text'">{{ message }}</p>

    <div class="geo-grid">
      <!-- 控制点版次链 -->
      <article class="geo-card">
        <h3>控制点版次链</h3>
        <label class="create-field">
          <span>控制点</span>
          <select v-model="selectedPoint" @change="loadVersions">
            <option v-for="p in state.points" :key="p.code" :value="p.code">{{ p.code }}（{{ p.name }}）</option>
          </select>
        </label>
        <table class="data-table">
          <thead>
            <tr><th>坐标版</th><th>生效版次</th><th>东坐标 E</th><th>北坐标 N</th><th>高程 H</th><th>依据</th></tr>
          </thead>
          <tbody>
            <tr v-for="v in versions" :key="`${v.code}-${v.version_no}`">
              <td>v{{ v.version_no }}</td>
              <td>第 {{ v.effective_edition }} 版</td>
              <td>{{ v.east.toFixed(3) }}</td>
              <td>{{ v.north.toFixed(3) }}</td>
              <td>{{ v.elevation.toFixed(3) }}</td>
              <td>{{ v.basis }}</td>
            </tr>
          </tbody>
        </table>
      </article>

      <!-- 交接登记 -->
      <article class="geo-card">
        <h3>旧成果交接追认</h3>
        <form @submit.prevent="submitHandover">
          <label class="create-field"><span>交接单号</span><input v-model="handoverForm.handover_no" required /></label>
          <label class="create-field"><span>交接标题</span><input v-model="handoverForm.title" required /></label>
          <label class="create-field"><span>修订依据文件</span><input v-model="handoverForm.basis_doc" required /></label>
          <label class="create-field"><span>说明</span><input v-model="handoverForm.note" /></label>
          <div v-for="(row, idx) in handoverForm.points" :key="idx" class="inline-row">
            <input v-model="row.point_code" placeholder="控制点号" required />
            <input v-model.number="row.version_no" type="number" placeholder="坐标版" required />
            <input v-model="row.source_doc" placeholder="旧成果来源" required />
            <button class="btn ghost" type="button" @click="handoverForm.points.splice(idx, 1)">删除</button>
          </div>
          <button class="btn" type="button" @click="addHandoverPoint">追加控制点</button>
          <button class="btn primary" type="submit">登记交接（追认）</button>
        </form>
      </article>

      <!-- 勘误登记 -->
      <article class="geo-card">
        <h3>勘误登记（幂等）</h3>
        <form @submit.prevent="submitErrata">
          <label class="create-field"><span>请求号 request_id（重发同号不重复生效）</span>
            <input v-model="errataForm.request_id" required /></label>
          <label class="create-field"><span>控制点</span>
            <select v-model="errataForm.point_code">
              <option v-for="p in state.points" :key="p.code" :value="p.code">{{ p.code }}</option>
            </select>
          </label>
          <label class="create-field"><span>更正轴向</span>
            <select v-model="errataForm.axis">
              <option value="N">北坐标 N</option>
              <option value="E">东坐标 E</option>
              <option value="H">高程 H</option>
            </select>
          </label>
          <label class="create-field"><span>修正量（米）</span>
            <input v-model.number="errataForm.delta" type="number" step="0.001" required /></label>
          <label class="create-field"><span>修订依据文件</span><input v-model="errataForm.basis_doc" required /></label>
          <label class="create-field"><span>实测误差（米，可选）</span>
            <input v-model.number="errataForm.measured_error" type="number" step="0.001" /></label>
          <label class="check-field">
            <input v-model="errataForm.armCrash" type="checkbox" />
            演练：本次事务落盘后模拟服务重启（回执丢失，再点登记即可幂等取回）
          </label>
          <button class="btn primary" type="submit">送达勘误</button>
        </form>
        <table class="data-table compact">
          <thead><tr><th>请求号</th><th>点</th><th>轴向</th><th>修正量</th><th>生效版次</th><th>依据</th></tr></thead>
          <tbody>
            <tr v-for="e in errataRows" :key="String(e.id)">
              <td>{{ e.request_id }}</td><td>{{ e.point_code }}</td><td>{{ e.axis }}</td>
              <td>{{ Number(e.delta).toFixed(3) }}</td><td>第 {{ e.applied_edition }} 版</td><td>{{ e.basis_doc }}</td>
            </tr>
          </tbody>
        </table>
      </article>

      <!-- 图件归档 -->
      <article class="geo-card wide">
        <h3>比例图归档（版次一致性校验）</h3>
        <form @submit.prevent="submitDrawing">
          <div class="form-cols">
            <label class="create-field"><span>图件标题</span><input v-model="drawingForm.title" required /></label>
            <label class="create-field"><span>绘图比例</span><input v-model="drawingForm.scale" placeholder="1:200" required /></label>
            <label class="create-field"><span>采用控制点版次</span>
              <input v-model.number="drawingForm.basis_edition" type="number" :min="1" :max="state.current_edition" required /></label>
            <label class="create-field"><span>交接单 id（可选）</span>
              <input v-model.number="drawingForm.handover_id" type="number" min="1" /></label>
            <label class="create-field"><span>请求号（可选，用于回执丢失重发）</span>
              <input v-model="drawingForm.request_id" /></label>
          </div>
          <h4>图框控制点（坐标必须与所选版次登记坐标完全一致）</h4>
          <div v-for="(row, idx) in drawingForm.frame" :key="idx" class="inline-row">
            <select v-model="row.point_code">
              <option v-for="p in state.points" :key="p.code" :value="p.code">{{ p.code }}</option>
            </select>
            <input v-model.number="row.east" type="number" step="0.001" placeholder="E" required />
            <input v-model.number="row.north" type="number" step="0.001" placeholder="N" required />
            <input v-model.number="row.elevation" type="number" step="0.001" placeholder="H" required />
            <button class="btn ghost" type="button" @click="drawingForm.frame.splice(idx, 1)">删除</button>
          </div>
          <button class="btn" type="button" @click="addFramePoint">追加控制点</button>
          <button class="btn primary" type="submit">提交归档</button>
        </form>

        <table class="data-table compact">
          <thead>
            <tr><th>归档号</th><th>标题</th><th>比例</th><th>依据版次</th><th>状态</th><th>可发布</th><th>重绘通知</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="d in drawings" :key="d.archive_no" :data-status="d.status">
              <td>{{ d.archive_no }}</td>
              <td>{{ d.title }}</td>
              <td>{{ d.scale }}</td>
              <td>第 {{ d.basis_edition }} 版</td>
              <td>
                <span :class="d.status === 'rejected' ? 'tag bad' : 'tag ok'">{{ statusText(d.status) }}</span>
                <div v-if="d.rejection_reason" class="cell-note">{{ d.rejection_reason }}</div>
              </td>
              <td>
                <span v-if="d.status === 'accepted'" :class="d.publishable ? 'tag ok' : 'tag warn'">
                  {{ d.publishable ? '可发布' : '须重绘' }}
                </span>
                <span v-else>—</span>
              </td>
              <td>{{ d.redraw_notices.length }}</td>
              <td class="row-actions">
                <button class="link" type="button" @click="showOffsets(d.archive_no)">偏移复算</button>
              </td>
            </tr>
          </tbody>
        </table>
      </article>

      <!-- 重绘队列 -->
      <article class="geo-card">
        <h3>重绘队列（原受理结果保留）</h3>
        <table class="data-table compact">
          <thead><tr><th>归档号</th><th>比例</th><th>受理版次</th><th>补图依据</th></tr></thead>
          <tbody>
            <tr v-for="q in redrawQueue" :key="q.archive_no">
              <td>{{ q.archive_no }}</td>
              <td>{{ q.scale }}</td>
              <td>第 {{ q.basis_edition }} 版</td>
              <td>
                <div v-for="n in q.notices" :key="n.errata_id" class="cell-note">{{ n.reason }}</div>
              </td>
            </tr>
            <tr v-if="!redrawQueue.length"><td colspan="4" class="empty-state">暂无待重绘图件</td></tr>
          </tbody>
        </table>
      </article>

      <!-- 偏移复算 -->
      <article v-if="offsetReport" class="geo-card wide">
        <h3>偏移复算：{{ offsetReport.archive_no }}（{{ offsetReport.scale }}）</h3>
        <p class="cell-note">
          图框依据：{{ offsetReport.frame_basis }}；受理版次 {{ offsetReport.basis_edition }}
          → 当前版次 {{ offsetReport.current_edition }}
        </p>
        <table class="data-table compact">
          <thead><tr><th>控制点</th><th>坐标版变化</th><th>ΔE</th><th>ΔN</th><th>ΔH</th><th>旧坐标(E/N/H)</th><th>当前坐标(E/N/H)</th></tr></thead>
          <tbody>
            <tr v-for="p in offsetReport.points" :key="p.point_code">
              <td>{{ p.point_code }}</td>
              <td>v{{ p.basis_version_no }} → v{{ p.current_version_no }}</td>
              <td :class="p.east_delta ? 'delta' : ''">{{ p.east_delta.toFixed(3) }}</td>
              <td :class="p.north_delta ? 'delta' : ''">{{ p.north_delta.toFixed(3) }}</td>
              <td :class="p.elevation_delta ? 'delta' : ''">{{ p.elevation_delta.toFixed(3) }}</td>
              <td>{{ p.old.east }} / {{ p.old.north }} / {{ p.old.elevation }}</td>
              <td>{{ p.current.east }} / {{ p.current.north }} / {{ p.current.elevation }}</td>
            </tr>
          </tbody>
        </table>
      </article>

      <!-- 审计事件 -->
      <article class="geo-card wide">
        <h3>领域事件流（重启后连续可回查）</h3>
        <table class="data-table compact">
          <thead><tr><th>#</th><th>事件</th><th>内容</th><th>时间(UTC)</th></tr></thead>
          <tbody>
            <tr v-for="ev in events" :key="String(ev.id)">
              <td>{{ ev.id }}</td><td>{{ ev.kind }}</td>
              <td class="event-payload">{{ JSON.stringify(ev.payload) }}</td>
              <td>{{ ev.created_at }}</td>
            </tr>
          </tbody>
        </table>
      </article>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import {
  geodeticApi,
  type DrawingRow,
  type FramePoint,
  type OffsetReport,
  type PointVersion,
} from '@/api/geodetic'

type State = { current_edition: number; points: { code: string; name: string }[]; drawings_total: number; redraw_queue_size: number }
type ErrataRow = Record<string, string | number>
type QueueRow = {
  id: number
  archive_no: string
  title: string
  scale: string
  basis_edition: number
  accepted_at: string
  notices: { errata_id: number; created_edition: number; reason: string }[]
}
type EventRow = { id: number; kind: string; payload: unknown; created_at: string }

const state = reactive<State>({ current_edition: 1, points: [], drawings_total: 0, redraw_queue_size: 0 })
const versions = ref<PointVersion[]>([])
const selectedPoint = ref('M07')
const errataRows = ref<ErrataRow[]>([])
const drawings = ref<DrawingRow[]>([])
const redrawQueue = ref<QueueRow[]>([])
const events = ref<EventRow[]>([])
const offsetReport = ref<OffsetReport | null>(null)
const message = ref('')
const messageError = ref(false)

const handoverForm = reactive({
  handover_no: '',
  title: '',
  basis_doc: '',
  note: '',
  points: [{ point_code: 'M07', version_no: 1, source_doc: '' }],
})
const errataForm = reactive({
  request_id: '',
  point_code: 'M07',
  axis: 'N',
  delta: 0.3,
  basis_doc: '',
  measured_error: undefined as number | undefined,
  armCrash: false,
})
const drawingForm = reactive({
  title: '',
  scale: '1:200',
  basis_edition: 1,
  handover_id: undefined as number | undefined,
  request_id: '',
  frame: [{ point_code: 'M07', east: 500, north: 1000, elevation: 12.5 }] as FramePoint[],
})

function flash(text: string, isError = false) {
  message.value = text
  messageError.value = isError
}

function statusText(status: string): string {
  return status === 'accepted' ? '已受理' : status === 'rejected' ? '已拒收' : status
}

async function loadVersions() {
  versions.value = await geodeticApi.pointVersions(selectedPoint.value)
}

function addHandoverPoint() {
  handoverForm.points.push({ point_code: 'M08', version_no: 1, source_doc: '' })
}

function addFramePoint() {
  drawingForm.frame.push({ point_code: 'M08', east: 0, north: 0, elevation: 0 })
}

async function reloadAll() {
  try {
    const snapshot = await geodeticApi.state()
    Object.assign(state, snapshot)
    await loadVersions()
    errataRows.value = (await geodeticApi.errata()) as unknown as ErrataRow[]
    drawings.value = await geodeticApi.drawings()
    redrawQueue.value = (await geodeticApi.redrawQueue()) as unknown as QueueRow[]
    events.value = (await geodeticApi.events()) as unknown as EventRow[]
  } catch (error) {
    flash(error instanceof Error ? error.message : '数据加载失败', true)
  }
}

async function submitHandover() {
  try {
    await geodeticApi.createHandover({ ...handoverForm, retroactive: true })
    flash(`交接单 ${handoverForm.handover_no} 已登记并追认旧成果`)
    await reloadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '交接登记失败', true)
  }
}

async function submitErrata() {
  try {
    if (errataForm.armCrash) {
      await geodeticApi.armCrash(errataForm.request_id)
    }
    const receipt = await geodeticApi.createErrata({
      request_id: errataForm.request_id,
      point_code: errataForm.point_code,
      axis: errataForm.axis,
      delta: errataForm.delta,
      basis_doc: errataForm.basis_doc,
      measured_error: errataForm.measured_error ?? null,
    }) as { replayed?: boolean; applied_edition: number }
    flash(
      receipt.replayed
        ? `幂等回放：勘误 ${errataForm.request_id} 未重复应用，仍为第 ${receipt.applied_edition} 版`
        : `勘误已应用，控制点版次推进到第 ${receipt.applied_edition} 版`,
    )
    await reloadAll()
  } catch (error) {
    // 演练场景：事务已落盘、回执 503，提示直接重发。
    flash(error instanceof Error ? error.message : '勘误送达失败', true)
    await reloadAll()
  }
}

async function submitDrawing() {
  try {
    const result = await geodeticApi.submitDrawing({
      title: drawingForm.title,
      scale: drawingForm.scale,
      basis_edition: drawingForm.basis_edition,
      handover_id: drawingForm.handover_id ?? null,
      request_id: drawingForm.request_id || null,
      frame: drawingForm.frame,
    }) as { archive_no: string; publishable: boolean; redraw_required: boolean }
    flash(
      result.redraw_required
        ? `图件 ${result.archive_no} 已受理但依据旧版次，须按新点位补图重绘`
        : `图件 ${result.archive_no} 受理成功且可发布`,
    )
    await reloadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '归档失败', true)
    await reloadAll()
  }
}

async function showOffsets(archiveNo: string) {
  try {
    offsetReport.value = await geodeticApi.offsets(archiveNo)
  } catch (error) {
    flash(error instanceof Error ? error.message : '偏移复算失败', true)
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.geo-page .ok-text { color: #047857; }
.geo-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
.geo-card { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
.geo-card.wide { grid-column: 1 / -1; }
.geo-card h3 { margin: 0 0 10px; font-size: 15px; }
.geo-card h4 { margin: 12px 0 6px; font-size: 13px; color: var(--muted); }
.compact { font-size: 12px; }
.compact th, .compact td { padding: 6px 8px; }
.inline-row { display: flex; gap: 8px; margin-bottom: 8px; align-items: center; }
.inline-row input, .inline-row select { flex: 1; min-width: 0; border: 1px solid var(--border); border-radius: 6px; padding: 7px; }
.form-cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
.check-field { display: flex; gap: 6px; align-items: center; font-size: 12px; color: var(--muted); margin: 8px 0; }
.tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; }
.tag.ok { background: #dcfce7; color: #166534; }
.tag.warn { background: #fef3c7; color: #92400e; }
.tag.bad { background: #fee2e2; color: #991b1b; }
.cell-note { font-size: 12px; color: var(--muted); margin-top: 4px; max-width: 320px; }
.delta { color: #b45309; font-weight: 600; }
.event-payload { font-family: ui-monospace, monospace; font-size: 11px; color: #475569; word-break: break-all; }
</style>

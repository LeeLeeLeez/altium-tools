import { useMemo, useState } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Input,
  Page,
  PageHeader,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type {
  PageProps,
  WindingConvertApply,
  WindingConvertBounds,
  WindingConvertPreview,
  WindingConvertReadBounds,
  WindingConvertStep2Apply,
  WindingConvertStep2Clear,
  WindingConvertStep2Read,
  WindingConvertStep3Apply,
  WindingConvertStep3Scan,
  WindingConvertStep4Apply,
  WindingConvertStep4Scan,
  WindingConvertStep5Apply,
  WindingConvertStep5Scan,
  WindingConvertStep6Apply,
  WindingConvertStep6Delete,
  WindingConvertStep6ReadVia,
  WindingConvertStep6Scan,
  WindingConvertStep7Apply,
  WindingConvertStep7Reset,
  WindingConvertStep7Scan,
} from '../types'

type TrimMode = 'strict' | 'center' | 'any_out'
type StepId = 'step1' | 'step2' | 'step3' | 'step4' | 'step5' | 'step6' | 'step7'
type S6Anchor = 'slot_bl' | 'frame_bl' | 'center'

const S6_ANCHORS: { id: S6Anchor; label: string; dx: string; dy: string }[] = [
  { id: 'slot_bl', label: '下磁芯孔左下角', dx: '8.0295', dy: '9.0125' },
  { id: 'frame_bl', label: '磁芯丝印框左下角', dx: '126.02', dy: '9.0125' },
  { id: 'center', label: '磁芯丝印框中心', dx: '0', dy: '0' },
]

const MODE_OPTIONS: { id: TrimMode; label: string; tip: string }[] = [
  {
    id: 'strict',
    label: '完全在板框外',
    tip: '仅删除包围盒完全落在新板框外部的对象（最安全，不会误删压边对象）',
  },
  {
    id: 'center',
    label: '中心在板框外',
    tip: '删除中心点落在新板框外部的对象（适合清理略微跨边界的器件/线）',
  },
  {
    id: 'any_out',
    label: '任意部分超出',
    tip: '只要包围盒有任意部分超出新板框即删除',
  },
]

const MIL_TO_MM = 0.0254

function fmtMm(milStr: string): string {
  const n = Number(milStr)
  if (!Number.isFinite(n)) return '—'
  return `${(n * MIL_TO_MM).toFixed(3)} mm`
}

function fmtBox(b: WindingConvertBounds | null | undefined): string {
  if (!b) return '—'
  return `X: [${b.left}, ${b.right}], Y: [${b.bottom}, ${b.top}]（${b.width} × ${b.height}）`
}

export default function WindingConvertPage({ setStatus, setStatusError }: PageProps) {
  const [step, setStep] = useState<StepId>('step1')

  // -------------------- Step 1 state --------------------
  const [readRes, setReadRes] = useState<WindingConvertReadBounds | null>(null)
  const [leftMil, setLeftMil] = useState('')
  const [rightMil, setRightMil] = useState('')
  const [bottomMil, setBottomMil] = useState('')
  const [topMil, setTopMil] = useState('')
  const [mode, setMode] = useState<TrimMode>('strict')
  const [tolMil, setTolMil] = useState('0.5')
  const [resizeBoard, setResizeBoard] = useState(true)
  const [deleteOutside, setDeleteOutside] = useState(true)
  const [deleteRefLines, setDeleteRefLines] = useState(false)
  const [preview, setPreview] = useState<WindingConvertPreview | null>(null)
  const [applyRes, setApplyRes] = useState<WindingConvertApply | null>(null)

  // -------------------- Step 2 state --------------------
  const [s2Read, setS2Read] = useState<WindingConvertStep2Read | null>(null)
  const [s2Repour, setS2Repour] = useState(true)
  const [s2Apply, setS2Apply] = useState<WindingConvertStep2Apply | null>(null)

  // -------------------- Step 3 state --------------------
  const [s3Net, setS3Net] = useState('Vout_6V')
  const [s3DelComp, setS3DelComp] = useState(true)
  const [s3AssignNet, setS3AssignNet] = useState(true)
  const [s3Repour, setS3Repour] = useState(true)
  const [s3Scan, setS3Scan] = useState<WindingConvertStep3Scan | null>(null)
  const [s3Apply, setS3Apply] = useState<WindingConvertStep3Apply | null>(null)

  // -------------------- Step 4 state --------------------
  const [s4JpPattern, setS4JpPattern] = useState('NetJP*_U_SR_Cout*_*')
  const [s4TargetNet, setS4TargetNet] = useState('Vout_6V')
  const [s4DeleteNet, setS4DeleteNet] = useState('SGND')
  const [s4ReassignJp, setS4ReassignJp] = useState(true)
  const [s4DeleteSgnd, setS4DeleteSgnd] = useState(true)
  const [s4Repour, setS4Repour] = useState(true)
  const [s4Scan, setS4Scan] = useState<WindingConvertStep4Scan | null>(null)
  const [s4Apply, setS4Apply] = useState<WindingConvertStep4Apply | null>(null)

  // -------------------- Step 5 state --------------------
  const [s5KeepText, setS5KeepText] = useState('Vout_6V, SWA, SWB, SGND')
  const [s5Force, setS5Force] = useState(true)
  const [s5Scan, setS5Scan] = useState<WindingConvertStep5Scan | null>(null)
  const [s5Apply, setS5Apply] = useState<WindingConvertStep5Apply | null>(null)

  // -------------------- Step 6 state --------------------
  const [s6SilkLayer, setS6SilkLayer] = useState('TopOverlay')
  const [s6Net, setS6Net] = useState('SGND')
  const [s6SizeMil, setS6SizeMil] = useState('15.748')
  const [s6HoleMil, setS6HoleMil] = useState('11.811')
  const [s6LowLayer, setS6LowLayer] = useState('MidLayer1')
  const [s6HighLayer, setS6HighLayer] = useState('MidLayer16')
  const [s6Anchor, setS6Anchor] = useState<S6Anchor>('slot_bl')
  const [s6DxMil, setS6DxMil] = useState('8.0295')
  const [s6DyMil, setS6DyMil] = useState('9.0125')
  const [s6Scan, setS6Scan] = useState<WindingConvertStep6Scan | null>(null)
  const [s6Apply, setS6Apply] = useState<WindingConvertStep6Apply | null>(null)

  // -------------------- Step 7 state --------------------
  const [s7Pair1, setS7Pair1] = useState('MidLayer3, MidLayer11')
  const [s7Pair2, setS7Pair2] = useState('MidLayer6, MidLayer14')
  const [s7NetTop, setS7NetTop] = useState('SWA')
  const [s7NetBot, setS7NetBot] = useState('SWB')
  const [s7SizeMil, setS7SizeMil] = useState('15.748')
  const [s7HoleMil, setS7HoleMil] = useState('11.811')
  const [s7XOffMil, setS7XOffMil] = useState('61.5')
  const [s7PitchMil, setS7PitchMil] = useState('29.7')
  const [s7ClearMil, setS7ClearMil] = useState('20')
  const [s7ChamferMil, setS7ChamferMil] = useState('10')
  const [s7Repour, setS7Repour] = useState(true)
  const [s7Scan, setS7Scan] = useState<WindingConvertStep7Scan | null>(null)
  const [s7Apply, setS7Apply] = useState<WindingConvertStep7Apply | null>(null)

  const [busy, setBusy] = useState<
    | ''
    | 'read'
    | 'preview'
    | 'apply'
    | 's2read'
    | 's2apply'
    | 's2clear'
    | 's3scan'
    | 's3apply'
    | 's4scan'
    | 's4apply'
    | 's5scan'
    | 's5apply'
    | 's6read'
    | 's6scan'
    | 's6apply'
    | 's6del'
    | 's7scan'
    | 's7apply'
    | 's7reset'
  >('')
  const [log, setLog] = useState<string[]>([])

  const parsedBounds = useMemo(() => {
    const l = Number(leftMil)
    const r = Number(rightMil)
    const b = Number(bottomMil)
    const t = Number(topMil)
    if (![l, r, b, t].every((v) => Number.isFinite(v))) return null
    const x1 = Math.min(l, r)
    const x2 = Math.max(l, r)
    const y1 = Math.min(b, t)
    const y2 = Math.max(b, t)
    if (x2 - x1 < 1 || y2 - y1 < 1) return null
    return {
      left: x1,
      right: x2,
      bottom: y1,
      top: y2,
      widthMil: x2 - x1,
      heightMil: y2 - y1,
      widthMm: (x2 - x1) * MIL_TO_MM,
      heightMm: (y2 - y1) * MIL_TO_MM,
    }
  }, [leftMil, rightMil, bottomMil, topMil])

  const appendLogs = (lines?: string[]) => {
    if (lines?.length) setLog((cur) => [...cur, ...lines])
  }

  // -------------------- Step 1 handlers --------------------
  const onReadBounds = async () => {
    setBusy('read')
    setStatus('正在读取 PCB 中选中的 4 条边界线 …')
    try {
      const r = await api.post<WindingConvertReadBounds>('/api/winding-convert/read-bounds')
      setReadRes(r)
      setLeftMil(String(r.bounds_mil.left))
      setRightMil(String(r.bounds_mil.right))
      setBottomMil(String(r.bounds_mil.bottom))
      setTopMil(String(r.bounds_mil.top))
      setPreview(null)
      setApplyRes(null)
      appendLogs(r.logs)
      const msg = `已读取四条边界线：${r.bounds_mm.width} × ${r.bounds_mm.height} mm`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 读取边界线失败：${msg}`])
      setStatusError(msg)
      toast.danger(`读取边界线失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onPreview = async () => {
    if (!parsedBounds) {
      toast.danger('请先读取或填写有效的四条边界坐标')
      return
    }
    setBusy('preview')
    setStatus('正在扫描新板框外的所有元素 …')
    try {
      const r = await api.post<WindingConvertPreview>('/api/winding-convert/preview-trim', {
        left: parsedBounds.left,
        right: parsedBounds.right,
        bottom: parsedBounds.bottom,
        top: parsedBounds.top,
        mode,
        tolerance_mil: Number(tolMil) || 0.5,
      })
      setPreview(r)
      appendLogs(r.logs)
      const msg = `预览完成：板框外共 ${r.total_outside} / ${r.total_all} 个元素待清理（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 预览失败：${msg}`])
      setStatusError(msg)
      toast.danger(`预览失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onApply = async () => {
    if (!parsedBounds) {
      toast.danger('请先读取或填写有效的四条边界坐标')
      return
    }
    if (!resizeBoard && !deleteOutside && !deleteRefLines) {
      toast.danger('请至少勾选一项要执行的操作')
      return
    }
    const modeLabel = MODE_OPTIONS.find((m) => m.id === mode)?.label ?? mode
    const actions: string[] = []
    if (resizeBoard) {
      actions.push(
        `调整板框为 ${parsedBounds.widthMm.toFixed(3)} × ${parsedBounds.heightMm.toFixed(3)} mm`,
      )
    }
    if (deleteOutside) {
      actions.push(
        `删除板框外所有元素（模式：${modeLabel}` +
          (preview ? `，预计约 ${preview.total_outside} 个` : '') +
          '）',
      )
    }
    if (deleteRefLines) {
      actions.push('删除选中的 4 条参考边界线')
    }
    const ok = await confirm({
      title: '执行第一步：板框调整与清理',
      description:
        `将在当前打开的 PCB 上执行以下修改：\n• ${actions.join('\n• ')}\n\n` +
        '此操作会直接修改 PCB，建议先确认已保存或做好快照。是否继续？',
      confirmText: '确认执行',
    })
    if (!ok) return

    setBusy('apply')
    setStatus('正在调整板框并清理板框外元素 …')
    try {
      const r = await api.post<WindingConvertApply>('/api/winding-convert/apply-trim', {
        left: parsedBounds.left,
        right: parsedBounds.right,
        bottom: parsedBounds.bottom,
        top: parsedBounds.top,
        mode,
        tolerance_mil: Number(tolMil) || 0.5,
        resize_board: resizeBoard,
        delete_outside: deleteOutside,
        delete_ref_lines: deleteRefLines,
        ref_lines: readRes?.lines_detail ?? [],
      })
      setApplyRes(r)
      setPreview(null)
      appendLogs(r.logs)
      const msg =
        `第一步完成：` +
        (r.board_resized ? '板框已更新，' : '') +
        `共删除板框外元素 ${r.total_deleted} 个` +
        (r.ref_deleted ? `、参考线 ${r.ref_deleted} 条` : '') +
        `（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  // -------------------- Step 2 handlers --------------------
  const onStep2Read = async () => {
    setBusy('s2read')
    setStatus('正在读取选中的连接片模板并规划 16 个 QC 块正反面（32 份） …')
    try {
      const r = await api.post<WindingConvertStep2Read>('/api/winding-convert/step2/read-template')
      setS2Read(r)
      setS2Apply(null)
      appendLogs(r.logs)
      const msg =
        `已读取连接片模板（${r.template.name || 'Polygon'}）：规划 ${r.summary.total} 份，` +
        `待生成 ${r.summary.pending} 份，右侧覆盖校验 ${r.summary.coverage_ok}/${r.summary.total}`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 读取连接片模板失败：${msg}`])
      setStatusError(msg)
      toast.danger(`读取连接片模板失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep2Apply = async () => {
    if (!s2Read) return
    if (!s2Read.summary.pending) {
      toast.success('32 份连接片均已存在，无需重复生成')
      return
    }
    const ok = await confirm({
      title: '执行第二步：批量绘制连接片',
      description:
        `将以模板 ${s2Read.template.name || '(当前选中铺铜)'}（${s2Read.template.source_block} · ${s2Read.template.layer}）为基准，` +
        `在 ${s2Read.block_count} 个 QC 块的正反面右侧生成剩余 ${s2Read.summary.pending} 份连接片` +
        `（连同模板与已有共 ${s2Read.summary.total} 份，下排自动按 Y=${s2Read.y_mid_mm} mm 镜像）。\n` +
        (s2Repour ? '放置完成后将自动触发 Repour。' : '仅放置轮廓，不立即 Repour。') +
        '\n是否继续？',
      confirmText: '批量生成',
    })
    if (!ok) return

    setBusy('s2apply')
    setStatus(`正在批量放置 ${s2Read.summary.pending} 份连接片 …`)
    try {
      const r = await api.post<WindingConvertStep2Apply>('/api/winding-convert/step2/apply', {
        token: s2Read.token,
        repour: s2Repour,
      })
      setS2Apply(r)
      appendLogs(r.logs)
      const msg =
        `第二步完成：新生成 ${r.created} 份连接片` +
        (r.failed ? `，失败 ${r.failed} 份` : '') +
        `（共 ${r.created + r.skipped} 份，耗时 ${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
      setS2Read(null)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 批量生成连接片失败：${msg}`])
      setStatusError(msg)
      toast.danger(`批量生成连接片失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep2Clear = async () => {
    const ok = await confirm({
      title: '清除已生成的连接片',
      description:
        '将删除所有由第二步批量生成的连接片（名称以 WC_CONN_ 开头），保留你手绘的原始模板。是否继续？',
      confirmText: '清除',
    })
    if (!ok) return
    setBusy('s2clear')
    setStatus('正在清除第二步生成的连接片 …')
    try {
      const r = await api.post<WindingConvertStep2Clear>('/api/winding-convert/step2/clear')
      setS2Read(null)
      setS2Apply(null)
      appendLogs(r.logs)
      const msg = `已清除 ${r.deleted} 份生成的连接片`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 清除连接片失败：${msg}`])
      setStatusError(msg)
      toast.danger(`清除连接片失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  // -------------------- Step 3 handlers --------------------
  const onStep3Scan = async () => {
    const netName = s3Net.trim() || 'Vout_6V'
    setBusy('s3scan')
    setStatus('正在扫描全板器件与 32 份连接片 …')
    try {
      const r = await api.post<WindingConvertStep3Scan>('/api/winding-convert/step3/scan', {
        target_net: netName,
      })
      setS3Scan(r)
      setS3Apply(null)
      appendLogs(r.logs)
      const msg =
        `扫描完成：板上器件 ${r.component_count} 个，连接片 ${r.connector_summary.total} 份` +
        `（待赋 ${r.target_net}：${r.connector_summary.need_update} 份）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第三步扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep3Apply = async () => {
    const netName = s3Net.trim() || 'Vout_6V'
    if (!s3DelComp && !s3AssignNet) {
      toast.danger('请至少勾选一项要执行的操作')
      return
    }
    const actions: string[] = []
    if (s3DelComp) {
      actions.push(
        `1. 删除当前 PCB 上所有 Component` +
          (s3Scan ? `（共 ${s3Scan.component_count} 个）` : ''),
      )
    }
    if (s3AssignNet) {
      actions.push(
        `2. 将全部连接片` +
          (s3Scan ? `（共 ${s3Scan.connector_summary.total} 份，待更新 ${s3Scan.connector_summary.need_update} 份）` : '（32 份）') +
          `的网络赋为 ${netName}`,
      )
    }
    if (s3Repour && s3AssignNet) {
      actions.push('3. 对全部连接片执行 Repour 重铺')
    }
    const ok = await confirm({
      title: '执行第三步：清器件并赋连接片网络',
      description:
        `将在当前打开的 PCB 上执行以下修改：\n• ${actions.join('\n• ')}\n\n` +
        '删除全板器件不可逆，请确认已保存或做好快照。是否继续？',
      confirmText: '确认执行',
    })
    if (!ok) return

    setBusy('s3apply')
    setStatus('正在赋连接片网络并删除全板器件 …')
    try {
      const r = await api.post<WindingConvertStep3Apply>('/api/winding-convert/step3/apply', {
        target_net: netName,
        delete_components: s3DelComp,
        assign_net: s3AssignNet,
        repour: s3Repour,
      })
      setS3Apply(r)
      setS3Scan(null)
      appendLogs(r.logs)
      const msg =
        `第三步完成：删除器件 ${r.components_deleted} 个，` +
        `连接片赋 ${r.target_net} 更新 ${r.connectors_updated}/${r.connectors_found} 份` +
        (r.repoured ? `（有效铺铜 ${r.poured_with_copper}/${r.repoured}）` : '') +
        `（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第三步执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  // -------------------- Step 4 handlers --------------------
  const onStep4Scan = async () => {
    setBusy('s4scan')
    setStatus('正在扫描 NetJP* 过孔/铺铜与 SGND 安装孔/过孔/铺铜 …')
    try {
      const r = await api.post<WindingConvertStep4Scan>('/api/winding-convert/step4/scan', {
        jp_pattern: s4JpPattern.trim() || 'NetJP*_U_SR_Cout*_*',
        target_net: s4TargetNet.trim() || 'Vout_6V',
        delete_net: s4DeleteNet.trim() || 'SGND',
      })
      setS4Scan(r)
      setS4Apply(null)
      appendLogs(r.logs)
      const msg =
        `扫描完成：NetJP 待改网（过孔 ${r.reassign.vias}，铺铜 ${r.reassign.polygons}）；` +
        `${r.delete_net} 待删（安装孔 ${r.delete.pads}，过孔 ${r.delete.vias}，铺铜 ${r.delete.polygons}）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第四步扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep4Apply = async () => {
    if (!s4ReassignJp && !s4DeleteSgnd) {
      toast.danger('请至少勾选一项要执行的操作')
      return
    }
    const jpPat = s4JpPattern.trim() || 'NetJP*_U_SR_Cout*_*'
    const tNet = s4TargetNet.trim() || 'Vout_6V'
    const dNet = s4DeleteNet.trim() || 'SGND'
    const actions: string[] = []
    if (s4ReassignJp) {
      actions.push(
        `1. 将所有匹配 ${jpPat} 的过孔与铺铜网络重赋为 ${tNet}` +
          (s4Scan ? `（过孔 ${s4Scan.reassign.vias} 个、铺铜 ${s4Scan.reassign.polygons} 个）` : ''),
      )
    }
    if (s4DeleteSgnd) {
      actions.push(
        `2. 删除所有网络为 ${dNet} 的安装孔(Pad) / 过孔(Via) / 铺铜(Polygon)` +
          (s4Scan
            ? `（安装孔 ${s4Scan.delete.pads}、过孔 ${s4Scan.delete.vias}、铺铜 ${s4Scan.delete.polygons}）`
            : ''),
      )
    }
    if (s4Repour) {
      actions.push(`3. 重铺顶/底层 ${tNet} 铺铜`)
    }
    const ok = await confirm({
      title: '执行第四步：NetJP 改网与清 SGND',
      description:
        `将在当前打开的 PCB 上执行以下修改：\n• ${actions.join('\n• ')}\n\n` +
        '此操作会直接修改 PCB，是否继续？',
      confirmText: '确认执行',
    })
    if (!ok) return

    setBusy('s4apply')
    setStatus('正在执行 NetJP 改网并清理 SGND 元素 …')
    try {
      const r = await api.post<WindingConvertStep4Apply>('/api/winding-convert/step4/apply', {
        jp_pattern: jpPat,
        target_net: tNet,
        delete_net: dNet,
        reassign_jp: s4ReassignJp,
        delete_sgnd: s4DeleteSgnd,
        repour_target: s4Repour,
      })
      setS4Apply(r)
      setS4Scan(null)
      appendLogs(r.logs)
      const msg =
        `第四步完成：NetJP 改网（过孔 ${r.jp_vias_updated}，铺铜 ${r.jp_polys_updated}），` +
        `删除 ${r.delete_net} 共 ${r.del_total} 个（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第四步执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  // -------------------- Step 5 handlers --------------------
  const onStep5Scan = async () => {
    setBusy('s5scan')
    setStatus('正在扫描板上所有网络 …')
    try {
      const r = await api.post<WindingConvertStep5Scan>('/api/winding-convert/step5/scan', {
        keep_nets: s5KeepText,
      })
      setS5Scan(r)
      setS5Apply(null)
      appendLogs(r.logs)
      const msg = `扫描完成：共 ${r.summary.total} 个网络，保留 ${r.summary.keep} 个，待删除 ${r.summary.delete} 个`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第五步扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep5Apply = async () => {
    const keepDesc = s5KeepText.trim() || 'Vout_6V, SWA, SWB, SGND'
    const ok = await confirm({
      title: '执行第五步：删除多余网络',
      description:
        `将仅保留以下网络：${keepDesc}\n` +
        `其余所有网络` +
        (s5Scan ? `（共 ${s5Scan.summary.delete} 个）` : '') +
        `将被从当前 PCB 删除` +
        (s5Force ? '（开启强制模式：若非保留网络仍挂有图元会一并解绑并删网）。' : '（安全模式：仅删除空网络）。') +
        '\n是否继续？',
      confirmText: '确认删除',
    })
    if (!ok) return

    setBusy('s5apply')
    setStatus('正在清理多余网络 …')
    try {
      const r = await api.post<WindingConvertStep5Apply>('/api/winding-convert/step5/apply', {
        keep_nets: s5KeepText,
        force: s5Force,
      })
      setS5Apply(r)
      setS5Scan(null)
      appendLogs(r.logs)
      const msg = `第五步完成：删除 ${r.deleted} 个多余网络，当前保留 ${r.remaining_nets.length} 个（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第五步执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  // -------------------- Step 6 handlers --------------------
  const s6Payload = () => ({
    silk_layer: s6SilkLayer.trim() || 'TopOverlay',
    net: s6Net.trim() || 'SGND',
    size_mil: Number(s6SizeMil) || 15.748,
    hole_size_mil: Number(s6HoleMil) || 11.811,
    low_layer: s6LowLayer.trim() || 'MidLayer1',
    high_layer: s6HighLayer.trim() || 'MidLayer16',
    anchor: s6Anchor,
    dx_mil: Number(s6DxMil) || 0,
    dy_mil: Number(s6DyMil) || 0,
  })

  const onStep6ReadVia = async () => {
    setBusy('s6read')
    setStatus('正在读取选中的参考过孔参数 …')
    try {
      const r = await api.post<WindingConvertStep6ReadVia>('/api/winding-convert/step6/read-via', {
        silk_layer: s6SilkLayer.trim() || 'TopOverlay',
        anchor: s6Anchor,
      })
      setS6Net(r.net)
      setS6SizeMil(String(r.size_mil))
      setS6HoleMil(String(r.hole_size_mil))
      setS6LowLayer(r.low_layer)
      setS6HighLayer(r.high_layer)
      setS6DxMil(String(r.dx_mil))
      setS6DyMil(String(r.dy_mil))
      setS6Scan(null)
      appendLogs(r.logs)
      const msg = `已读取参考过孔：${r.net} (${r.size_mil}/${r.hole_size_mil} mil, ${r.low_layer}→${r.high_layer})`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 读取参考过孔失败：${msg}`])
      setStatusError(msg)
      toast.danger(`读取参考过孔失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep6Scan = async () => {
    setBusy('s6scan')
    setStatus('正在识别 8 组磁芯外形丝印框并规划 SGND 过孔位置 …')
    try {
      const r = await api.post<WindingConvertStep6Scan>(
        '/api/winding-convert/step6/scan',
        s6Payload(),
      )
      setS6Scan(r)
      setS6Apply(null)
      appendLogs(r.logs)
      const msg = `扫描完成：识别 ${r.summary.total} 组磁芯丝印框，待放置 ${r.summary.pending} 个 ${r.net} 过孔（已有 ${r.summary.exists} 个）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第六步扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep6Apply = async () => {
    const p = s6Payload()
    const ok = await confirm({
      title: '执行第六步：磁芯丝印框放置 SGND 过孔',
      description:
        `将在识别到的 ${s6Scan ? s6Scan.summary.total : 8} 组磁芯外形丝印框位置批量放置网络为 ${p.net} 的过孔` +
        `（焊盘 ${p.size_mil} mil / 孔径 ${p.hole_size_mil} mil，层对 ${p.low_layer}→${p.high_layer}，` +
        (s6Scan ? `待新建 ${s6Scan.summary.pending} 个、跳过已有 ${s6Scan.summary.exists} 个` : '已存在位置自动跳过') +
        '）。\n是否继续？',
      confirmText: '放置过孔',
    })
    if (!ok) return

    setBusy('s6apply')
    setStatus(`正在放置 ${p.net} 过孔 …`)
    try {
      const r = await api.post<WindingConvertStep6Apply>('/api/winding-convert/step6/apply', p)
      setS6Apply(r)
      setS6Scan(null)
      appendLogs(r.logs)
      const msg = `第六步完成：新建 ${r.placed} 个过孔，跳过已有 ${r.skipped} 个（共 ${r.total} 个，耗时 ${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第六步执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep6Delete = async () => {
    const p = s6Payload()
    const cnt = s6Scan?.summary.exists ?? 0
    const ok = await confirm({
      title: '批量删除磁芯位置已有过孔',
      description:
        `将删除在 8 组磁芯丝印框目标位置扫描到的 ${cnt > 0 ? `${cnt} 处` : '所有'} ${p.net} 过孔` +
        '（仅删除目标坐标 ±2 mil 范围内的同网络过孔，不影响其它位置）。\n是否继续？',
      confirmText: '批量删除',
    })
    if (!ok) return

    setBusy('s6del')
    setStatus(`正在批量删除 8 组磁芯位置的已有 ${p.net} 过孔 …`)
    try {
      const r = await api.post<WindingConvertStep6Delete>(
        '/api/winding-convert/step6/delete-existing',
        p,
      )
      setS6Apply(null)
      appendLogs(r.logs)
      const msg = `已批量删除 ${r.deleted} 个 ${r.net} 过孔（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
      // 删除后自动刷新一次扫描结果，方便直接重新放置
      try {
        const rescan = await api.post<WindingConvertStep6Scan>(
          '/api/winding-convert/step6/scan',
          p,
        )
        setS6Scan(rescan)
      } catch {
        setS6Scan(null)
      }
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 批量删除过孔失败：${msg}`])
      setStatusError(msg)
      toast.danger(`批量删除失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  // -------------------- Step 7 handlers --------------------
  const s7Payload = () => ({
    pair1_layers: s7Pair1,
    pair2_layers: s7Pair2,
    net_top: s7NetTop.trim() || 'SWA',
    net_bot: s7NetBot.trim() || 'SWB',
    size_mil: Number(s7SizeMil) || 15.748,
    hole_size_mil: Number(s7HoleMil) || 11.811,
    low_layer: 'TopLayer',
    high_layer: 'BottomLayer',
    x_offset_mil: Number(s7XOffMil) || 61.5,
    via_pitch_mil: Number(s7PitchMil) || 29.7,
    clearance_mil: Number(s7ClearMil) || 20,
    chamfer_mil: Number(s7ChamferMil) || 10,
    repour: s7Repour,
  })

  const onStep7Scan = async () => {
    setBusy('s7scan')
    setStatus('正在扫描原边并联绕组铺铜并规划 8 个过孔与避让挖空 …')
    try {
      const r = await api.post<WindingConvertStep7Scan>(
        '/api/winding-convert/step7/scan',
        s7Payload(),
      )
      setS7Scan(r)
      setS7Apply(null)
      appendLogs(r.logs)
      const msg =
        `扫描完成：过孔待放 ${r.summary.vias_pending}/${r.summary.vias_total}，` +
        `铺铜待挖空 ${r.summary.cuts_pending}/${r.summary.cuts_total}`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第七步扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep7Apply = async () => {
    const p = s7Payload()
    const ok = await confirm({
      title: '执行第七步：原边并联过孔与避让挖空',
      description:
        `将在左端连接耳执行：\n` +
        `• 1. 放置 8 个并联通孔（${p.pair1_layers} 走外侧对，${p.pair2_layers} 走内侧对，网络 ${p.net_top}/${p.net_bot}）\n` +
        `• 2. 对 8 块原边绕组铺铜挖去不属于本并联层组过孔的铜（中心避让 ${p.clearance_mil} mil，倒角 ${p.chamfer_mil} mil）\n` +
        (s7Repour ? '• 3. 重铺 8 块原边铺铜\n' : '') +
        '\n是否继续？',
      confirmText: '执行第七步',
    })
    if (!ok) return

    setBusy('s7apply')
    setStatus('正在放置 8 个原边并联过孔并挖空避让异组过孔 …')
    try {
      const r = await api.post<WindingConvertStep7Apply>('/api/winding-convert/step7/apply', p)
      setS7Apply(r)
      setS7Scan(null)
      appendLogs(r.logs)
      const msg =
        `第七步完成：新建过孔 ${r.vias_placed} 个，挖空重建铺铜 ${r.cuts_applied} 块，重铺 ${r.repoured} 块（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 第七步执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onStep7Reset = async () => {
    const p = s7Payload()
    const ok = await confirm({
      title: '还原第七步（删过孔并填平挖空）',
      description:
        '将删除左端 8 个原边并联过孔，并将 8 块原边绕组铺铜左端的异组避让挖空填平重铺，方便重新调整参数测试。是否继续？',
      confirmText: '确认还原',
    })
    if (!ok) return

    setBusy('s7reset')
    setStatus('正在删除 8 个并联过孔并填平 8 块铺铜挖空 …')
    try {
      const r = await api.post<WindingConvertStep7Reset>('/api/winding-convert/step7/reset', p)
      setS7Apply(null)
      setS7Scan(null)
      appendLogs(r.logs)
      const msg = `已还原第七步：删过孔 ${r.vias_deleted} 个，填平铺铜 ${r.polys_filled} 块（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      appendLogs([`❌ 还原第七步失败：${msg}`])
      setStatusError(msg)
      toast.danger(`还原失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="pcb_winding流程化转换"
        description="按步骤将原始完整 PCB 转换为纯 PCB Winding 形式（支持逐步扩展流程节点）"
      />

      <div className="pg-col">
        {/* 流程步骤切换条 */}
        <Card>
          <CardBody>
            <div className="btn-row" style={{ alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <Button
                size="sm"
                variant={step === 'step1' ? 'accent' : 'outline'}
                onClick={() => setStep('step1')}
              >
                步骤 1 · 板框调整与框外清理
              </Button>
              <Button
                size="sm"
                variant={step === 'step2' ? 'accent' : 'outline'}
                onClick={() => setStep('step2')}
              >
                步骤 2 · 连接片绘制（32 份）
              </Button>
              <Button
                size="sm"
                variant={step === 'step3' ? 'accent' : 'outline'}
                onClick={() => setStep('step3')}
              >
                步骤 3 · 清器件并赋连接片网络
              </Button>
              <Button
                size="sm"
                variant={step === 'step4' ? 'accent' : 'outline'}
                onClick={() => setStep('step4')}
              >
                步骤 4 · NetJP 改网与清 SGND
              </Button>
              <Button
                size="sm"
                variant={step === 'step5' ? 'accent' : 'outline'}
                onClick={() => setStep('step5')}
              >
                步骤 5 · 清理多余网络
              </Button>
              <Button
                size="sm"
                variant={step === 'step6' ? 'accent' : 'outline'}
                onClick={() => setStep('step6')}
              >
                步骤 6 · 磁芯丝印框放 SGND 过孔
              </Button>
              <Button
                size="sm"
                variant={step === 'step7' ? 'accent' : 'outline'}
                onClick={() => setStep('step7')}
              >
                步骤 7 · 原边并联过孔与避让挖空
              </Button>
              <span style={{ flex: 1 }} />
              {applyRes?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 1 已完成（删 {applyRes.total_deleted} 个）
                </Badge>
              )}
              {s2Apply?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 2 已完成（新建 {s2Apply.created} 份）
                </Badge>
              )}
              {s3Apply?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 3 已完成（删器件 {s3Apply.components_deleted}，赋网 {s3Apply.connectors_updated}）
                </Badge>
              )}
              {s4Apply?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 4 已完成（改网 {s4Apply.jp_vias_updated + s4Apply.jp_polys_updated}，删 {s4Apply.del_total}）
                </Badge>
              )}
              {s5Apply?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 5 已完成（删网 {s5Apply.deleted}，剩 {s5Apply.remaining_nets.length}）
                </Badge>
              )}
              {s6Apply?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 6 已完成（新建 {s6Apply.placed}，共 {s6Apply.total} 过孔）
                </Badge>
              )}
              {s7Apply?.ok && (
                <Badge tone="success" variant="soft">
                  步骤 7 已完成（过孔 {s7Apply.vias_placed}，挖空 {s7Apply.cuts_applied} 块）
                </Badge>
              )}
            </div>
          </CardBody>
        </Card>

        {/* ==================== 步骤 1：板框调整与清理 ==================== */}
        {step === 'step1' && (
          <>
            <Card>
              <CardHeader
                title="第一步：板框调整与删除板框外元素"
                description="先在 Altium PCB 中选中 4 条边界线（2 条竖直线 + 2 条水平线），点「读取选中 4 条边界线」自动提取四个边界"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onReadBounds}
                      loading={busy === 'read'}
                      disabled={!!busy}
                    >
                      读取选中 4 条边界线
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={onPreview}
                      loading={busy === 'preview'}
                      disabled={!!busy || !parsedBounds}
                    >
                      预览板框外元素
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onApply}
                      loading={busy === 'apply'}
                      disabled={!!busy || !parsedBounds}
                    >
                      执行板框调整与清理
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                    gap: 12,
                  }}
                >
                  <div>
                    <span className="section-label">左边界 X (mil) · {fmtMm(leftMil)}</span>
                    <Input
                      size="sm"
                      value={leftMil}
                      onChange={setLeftMil}
                      placeholder="左竖直线 X (mil)"
                    />
                  </div>
                  <div>
                    <span className="section-label">右边界 X (mil) · {fmtMm(rightMil)}</span>
                    <Input
                      size="sm"
                      value={rightMil}
                      onChange={setRightMil}
                      placeholder="右竖直线 X (mil)"
                    />
                  </div>
                  <div>
                    <span className="section-label">下边界 Y (mil) · {fmtMm(bottomMil)}</span>
                    <Input
                      size="sm"
                      value={bottomMil}
                      onChange={setBottomMil}
                      placeholder="下水平线 Y (mil)"
                    />
                  </div>
                  <div>
                    <span className="section-label">上边界 Y (mil) · {fmtMm(topMil)}</span>
                    <Input
                      size="sm"
                      value={topMil}
                      onChange={setTopMil}
                      placeholder="上水平线 Y (mil)"
                    />
                  </div>
                  <div>
                    <span className="section-label">边界容差 (mil) · {fmtMm(tolMil)}</span>
                    <Input
                      size="sm"
                      value={tolMil}
                      onChange={setTolMil}
                      placeholder="默认 0.5"
                    />
                  </div>
                </div>

                {parsedBounds && (
                  <>
                    <div className="stack-gap" />
                    <Text variant="caption" tone="subtle">
                      目标新板框尺寸：
                      <strong>
                        {parsedBounds.widthMm.toFixed(3)} × {parsedBounds.heightMm.toFixed(3)} mm
                      </strong>
                      （{parsedBounds.widthMil.toFixed(2)} × {parsedBounds.heightMil.toFixed(2)} mil）
                      {readRes?.current_outline_mm && (
                        <>
                          {' '}
                          ｜ 当前板框（mm）：{fmtBox(readRes.current_outline_mm)}
                        </>
                      )}
                    </Text>
                  </>
                )}

                <div className="stack-gap" />
                <span className="section-label">框外判定方式</span>
                <div className="btn-row" style={{ flexWrap: 'wrap' }}>
                  {MODE_OPTIONS.map((m) => (
                    <Button
                      key={m.id}
                      size="sm"
                      variant={mode === m.id ? 'accent' : 'outline'}
                      onClick={() => {
                        setMode(m.id)
                        setPreview(null)
                      }}
                    >
                      {m.label}
                    </Button>
                  ))}
                </div>
                <Text variant="caption" tone="subtle" className="hint-text">
                  {MODE_OPTIONS.find((m) => m.id === mode)?.tip}
                </Text>

                <div className="stack-gap" />
                <span className="section-label">执行内容</span>
                <div className="btn-row" style={{ flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    variant={resizeBoard ? 'accent' : 'outline'}
                    onClick={() => setResizeBoard((v) => !v)}
                  >
                    {resizeBoard ? '✓ ' : ''}更新板框为新边界
                  </Button>
                  <Button
                    size="sm"
                    variant={deleteOutside ? 'accent' : 'outline'}
                    onClick={() => setDeleteOutside((v) => !v)}
                  >
                    {deleteOutside ? '✓ ' : ''}删除板框外所有元素
                  </Button>
                  <Button
                    size="sm"
                    variant={deleteRefLines ? 'accent' : 'outline'}
                    onClick={() => setDeleteRefLines((v) => !v)}
                    disabled={!readRes?.lines_detail?.length}
                  >
                    {deleteRefLines ? '✓ ' : ''}同时删除 4 条参考边界线
                  </Button>
                </div>

                {readRes?.lines_detail?.length ? (
                  <>
                    <div className="stack-gap" />
                    <span className="section-label">已识别的四条边界线</span>
                    <Table
                      label="边界线明细"
                      columns={[
                        { key: 'label', header: '边界' },
                        { key: 'layer', header: '所在层' },
                        { key: 'coord_mm', header: '坐标 (mm)' },
                        { key: 'coord_mil', header: '坐标 (mil)' },
                        { key: 'length_mm', header: '线段长度 (mm)' },
                      ]}
                      data={readRes.lines_detail.map((ln) => ({
                        key: ln.side,
                        label: ln.label,
                        layer: ln.layer || '—',
                        coord_mm: `${ln.coord_mm}`,
                        coord_mil: `${ln.coord_mil}`,
                        length_mm: `${ln.length_mm}`,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={200}
                    />
                  </>
                ) : null}
              </CardBody>
            </Card>

            {(preview || applyRes) && (
              <Card>
                <CardHeader
                  title={applyRes ? '第一步执行结果' : '板框外元素预览（只读）'}
                  description={
                    applyRes
                      ? `板框${applyRes.board_resized ? '已更新' : '未修改'}，共删除 ${applyRes.total_deleted} 个板框外元素（耗时 ${applyRes.seconds} s）`
                      : `扫描耗时 ${preview?.seconds} s，共发现 ${preview?.total_outside} / ${preview?.total_all} 个板框外元素`
                  }
                />
                <CardBody>
                  {applyRes ? (
                    <Table
                      label="删除统计"
                      columns={[
                        { key: 'label', header: '元素类型' },
                        { key: 'deleted', header: '已删除数量' },
                      ]}
                      data={applyRes.by_type.map((r) => ({
                        key: r.key,
                        label: r.label,
                        deleted: String(r.deleted),
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={320}
                      scroll
                    />
                  ) : preview ? (
                    <>
                      <Table
                        label="按类型统计"
                        columns={[
                          { key: 'label', header: '元素类型' },
                          { key: 'outside', header: '板框外（待删除）' },
                          { key: 'keep', header: '板框内（保留）' },
                          { key: 'total', header: '总数' },
                        ]}
                        data={preview.summary.map((r) => ({
                          key: r.key,
                          label: r.label,
                          outside: String(r.outside),
                          keep: String(r.keep),
                          total: String(r.total),
                        }))}
                        rowKey={(r) => r.key}
                        maxHeight={300}
                        scroll
                      />
                      {preview.samples.length > 0 && (
                        <>
                          <div className="stack-gap" />
                          <span className="section-label">
                            板框外对象抽样（显示前 {preview.samples.length} 项）
                          </span>
                          <Table
                            label="板框外抽样"
                            columns={[
                              { key: 'label', header: '类型' },
                              { key: 'name', header: '标识/网络' },
                              { key: 'layer', header: '层' },
                              { key: 'center', header: '中心坐标 (mm)' },
                            ]}
                            data={preview.samples.map((s, idx) => ({
                              key: `${idx}`,
                              label: s.label,
                              name: s.name,
                              layer: s.layer,
                              center: `(${s.center_mm[0]}, ${s.center_mm[1]})`,
                            }))}
                            rowKey={(r) => r.key}
                            maxHeight={260}
                            scroll
                          />
                        </>
                      )}
                    </>
                  ) : null}
                </CardBody>
              </Card>
            )}
          </>
        )}

        {/* ==================== 步骤 2：连接片绘制（32 份） ==================== */}
        {step === 'step2' && (
          <>
            <Card>
              <CardHeader
                title="第二步：连接片绘制（16 个 QC 块正反面右侧 · 共 32 份）"
                description="在 PCB 中选中已手绘的 1 个连接片铺铜（如组 1 QC 块 Top 面右侧连接片），自动对齐并铺满全部 16 个 QC 块的正反面"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onStep2Read}
                      loading={busy === 's2read'}
                      disabled={!!busy}
                    >
                      读取选中连接片模板
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onStep2Apply}
                      loading={busy === 's2apply'}
                      disabled={!!busy || !s2Read || !s2Read.summary.pending}
                    >
                      批量生成剩余连接片
                      {s2Read ? `（${s2Read.summary.pending} 份）` : ''}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={onStep2Clear}
                      loading={busy === 's2clear'}
                      disabled={!!busy}
                    >
                      清除已生成连接片
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <Text variant="caption" tone="subtle" className="hint-text">
                  1. 在 Altium PCB 中选中你画好的单个连接片（Polygon Pour，覆盖该 QC 块右侧 MOS 与右侧电容阵列）；
                  2. 点「读取选中连接片模板」自动识别 16 个 QC 块（上排 8 块 + 下排 8 块）的精确 X 间距与上下排 Y 镜像轴，并校验 32 份轮廓是否全部覆盖各块右侧 MOS 与电容列；
                  3. 确认预览无误后点「批量生成剩余连接片」一次性生成剩余 31 份（含模板共 32 份）。
                </Text>

                <div className="stack-gap" />
                <div className="btn-row" style={{ alignItems: 'center', flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    variant={s2Repour ? 'accent' : 'outline'}
                    onClick={() => setS2Repour((v) => !v)}
                  >
                    {s2Repour ? '✓ ' : ''}放置后立即 Repour
                  </Button>
                  {s2Read && (
                    <Text variant="caption" tone="subtle">
                      模板：<strong>{s2Read.template.name || '(无名)'}</strong>（{s2Read.template.source_block} · {s2Read.template.layer}，{s2Read.template.vertices} 顶点，{s2Read.template.size_mm[0]} × {s2Read.template.size_mm[1]} mm，面积 {s2Read.template.area_mm2} mm²）
                      ｜ 镜像轴 Y = <strong>{s2Read.y_mid_mm} mm</strong>（{s2Read.anchor_source}）
                    </Text>
                  )}
                </div>

                <div className="stack-gap" />
                {s2Read ? (
                  <>
                    <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                      <Badge tone="neutral" variant="soft">
                        总计 {s2Read.summary.total} 份
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        待生成 {s2Read.summary.pending} 份
                      </Badge>
                      <Badge tone="success" variant="soft">
                        模板/已有 {s2Read.summary.template + s2Read.summary.exists} 份
                      </Badge>
                      <Badge
                        tone={s2Read.summary.coverage_ok === s2Read.summary.total ? 'success' : 'warning'}
                        variant="soft"
                      >
                        右侧覆盖校验 {s2Read.summary.coverage_ok}/{s2Read.summary.total}
                      </Badge>
                    </div>
                    <Table
                      label="32 份连接片布置计划"
                      columns={[
                        { key: 'seq', header: '#' },
                        { key: 'row', header: '排' },
                        { key: 'block', header: 'QC 块' },
                        { key: 'layer', header: '面' },
                        { key: 'transform', header: '定位变换' },
                        { key: 'bbox', header: '包围盒 (mm)' },
                        { key: 'cov', header: '右侧覆盖校验' },
                        { key: 'status', header: '状态' },
                      ]}
                      data={s2Read.targets.map((t) => ({
                        key: `${t.seq}`,
                        seq: String(t.seq),
                        row: t.row_label,
                        block: t.block,
                        layer: t.layer_label,
                        transform: t.transform,
                        bbox: `[${t.bbox_mm[0]}, ${t.bbox_mm[1]}] ~ [${t.bbox_mm[2]}, ${t.bbox_mm[3]}]`,
                        cov: `${t.coverage_ok ? '✓ ' : '⚠ '}${t.coverage_note}`,
                        status: t.status_label,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={420}
                      scroll
                    />
                  </>
                ) : (
                  <Text variant="caption" tone="subtle">
                    还没有读取连接片模板。请先在 PCB 中选中组 1 QC 块 Top 面的连接片，然后点右上角「读取选中连接片模板」。
                  </Text>
                )}
              </CardBody>
            </Card>
          </>
        )}

        {/* ==================== 步骤 3：清器件 + 赋连接片网络 ==================== */}
        {step === 'step3' && (
          <>
            <Card>
              <CardHeader
                title="第三步：删除全板器件并将 32 个连接片赋为 Vout_6V"
                description="严格按顺序执行：① 先删除板上全部 Component → ② 再将全部 32 份连接片（含手绘模板）网络赋为 Vout_6V → ③ 最后重铺连接片"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onStep3Scan}
                      loading={busy === 's3scan'}
                      disabled={!!busy}
                    >
                      扫描器件与连接片
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onStep3Apply}
                      loading={busy === 's3apply'}
                      disabled={!!busy}
                    >
                      执行第三步
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'minmax(180px, 240px) 1fr',
                    gap: 12,
                    alignItems: 'end',
                  }}
                >
                  <div>
                    <span className="section-label">连接片目标网络</span>
                    <Input
                      size="sm"
                      value={s3Net}
                      onChange={setS3Net}
                      placeholder="默认 Vout_6V"
                    />
                  </div>
                  <div className="btn-row" style={{ flexWrap: 'wrap' }}>
                    <Button
                      size="sm"
                      variant={s3DelComp ? 'accent' : 'outline'}
                      onClick={() => setS3DelComp((v) => !v)}
                    >
                      {s3DelComp ? '✓ ' : ''}删除板上所有 Component
                    </Button>
                    <Button
                      size="sm"
                      variant={s3AssignNet ? 'accent' : 'outline'}
                      onClick={() => setS3AssignNet((v) => !v)}
                    >
                      {s3AssignNet ? '✓ ' : ''}连接片网络赋为 {s3Net.trim() || 'Vout_6V'}
                    </Button>
                    <Button
                      size="sm"
                      variant={s3Repour ? 'accent' : 'outline'}
                      onClick={() => setS3Repour((v) => !v)}
                      disabled={!s3AssignNet}
                    >
                      {s3Repour ? '✓ ' : ''}完成后立即 Repour 连接片
                    </Button>
                  </div>
                </div>

                <div className="stack-gap" />
                {s3Apply ? (
                  <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="success" variant="soft">
                      已删除器件 {s3Apply.components_deleted} 个（残留 {s3Apply.components_remaining}）
                    </Badge>
                    <Badge tone="success" variant="soft">
                      连接片赋 {s3Apply.target_net}：{s3Apply.connectors_updated} 更新 / {s3Apply.connectors_skipped} 原一致（共 {s3Apply.connectors_found} 份）
                    </Badge>
                    {s3Apply.repoured > 0 && (
                      <Badge tone="accent" variant="soft">
                        Repour 有效铺铜 {s3Apply.poured_with_copper}/{s3Apply.repoured}
                      </Badge>
                    )}
                  </div>
                ) : s3Scan ? (
                  <>
                    <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                      <Badge tone={s3Scan.component_count > 0 ? 'warning' : 'success'} variant="soft">
                        板上器件：{s3Scan.component_count} 个
                      </Badge>
                      <Badge
                        tone={s3Scan.connector_summary.total === 32 ? 'success' : 'warning'}
                        variant="soft"
                      >
                        识别连接片：{s3Scan.connector_summary.total} 份
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        待赋 {s3Scan.target_net}：{s3Scan.connector_summary.need_update} 份
                      </Badge>
                      <Badge tone={s3Scan.net_exists ? 'success' : 'danger'} variant="soft">
                        网络 {s3Scan.target_net}：{s3Scan.net_exists ? '存在' : '不存在'}
                      </Badge>
                    </div>

                    {s3Scan.component_by_pattern.length > 0 && (
                      <>
                        <span className="section-label">
                          待删除器件封装统计（共 {s3Scan.component_count} 个）
                        </span>
                        <Table
                          label="器件封装统计"
                          columns={[
                            { key: 'pattern', header: '封装 (Pattern)' },
                            { key: 'count', header: '数量' },
                          ]}
                          data={s3Scan.component_by_pattern.map((r) => ({
                            key: r.pattern,
                            pattern: r.pattern,
                            count: String(r.count),
                          }))}
                          rowKey={(r) => r.key}
                          maxHeight={180}
                          scroll
                        />
                        <div className="stack-gap" />
                      </>
                    )}

                    <span className="section-label">
                      已识别连接片明细（共 {s3Scan.connectors.length} 份）
                    </span>
                    <Table
                      label="连接片清单"
                      columns={[
                        { key: 'seq', header: '#' },
                        { key: 'name', header: '铺铜名称' },
                        { key: 'source', header: '来源' },
                        { key: 'layer', header: '面' },
                        { key: 'net', header: '当前网络' },
                        { key: 'area', header: '面积 (mm²)' },
                        { key: 'state', header: '待处理' },
                      ]}
                      data={s3Scan.connectors.map((c) => ({
                        key: `${c.seq}`,
                        seq: String(c.seq),
                        name: c.name || '—',
                        source: c.source_tag,
                        layer: c.layer_label,
                        net: c.net || 'No Net',
                        area: String(c.area_mm2),
                        state: c.need_update ? `→ ${s3Scan.target_net}` : '✓ 已一致',
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={340}
                      scroll
                    />
                  </>
                ) : (
                  <Text variant="caption" tone="subtle">
                    点击右上角「扫描器件与连接片」预览待删除器件和 32 份连接片，或直接点「执行第三步」开始转换。
                  </Text>
                )}
              </CardBody>
            </Card>
          </>
        )}

        {/* ==================== 步骤 4：NetJP 改网 + 清理 SGND ==================== */}
        {step === 'step4' && (
          <>
            <Card>
              <CardHeader
                title="第四步：NetJP 过孔/铺铜改网为 Vout_6V，并清理 SGND 安装孔/过孔/铺铜"
                description="① 将所有 NetJPx_U_SR_Coutx_x 的过孔和铺铜重赋为 Vout_6V → ② 删除所有网络为 SGND 的安装孔(Pad)/过孔(Via)/铺铜(Polygon) → ③ 可选重铺顶/底层 Vout_6V"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onStep4Scan}
                      loading={busy === 's4scan'}
                      disabled={!!busy}
                    >
                      扫描预览
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onStep4Apply}
                      loading={busy === 's4apply'}
                      disabled={!!busy}
                    >
                      执行第四步
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
                    gap: 12,
                  }}
                >
                  <div>
                    <span className="section-label">NetJP 匹配规则（通配符）</span>
                    <Input
                      size="sm"
                      value={s4JpPattern}
                      onChange={setS4JpPattern}
                      placeholder="NetJP*_U_SR_Cout*_*"
                    />
                  </div>
                  <div>
                    <span className="section-label">重赋目标网络</span>
                    <Input
                      size="sm"
                      value={s4TargetNet}
                      onChange={setS4TargetNet}
                      placeholder="Vout_6V"
                    />
                  </div>
                  <div>
                    <span className="section-label">清理网络（不区分大小写）</span>
                    <Input
                      size="sm"
                      value={s4DeleteNet}
                      onChange={setS4DeleteNet}
                      placeholder="SGND"
                    />
                  </div>
                </div>

                <div className="stack-gap" />
                <div className="btn-row" style={{ flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    variant={s4ReassignJp ? 'accent' : 'outline'}
                    onClick={() => setS4ReassignJp((v) => !v)}
                  >
                    {s4ReassignJp ? '✓ ' : ''}NetJP 过孔/铺铜改网为 {s4TargetNet.trim() || 'Vout_6V'}
                  </Button>
                  <Button
                    size="sm"
                    variant={s4DeleteSgnd ? 'accent' : 'outline'}
                    onClick={() => setS4DeleteSgnd((v) => !v)}
                  >
                    {s4DeleteSgnd ? '✓ ' : ''}删除 {s4DeleteNet.trim() || 'SGND'} 安装孔 / 过孔 / 铺铜
                  </Button>
                  <Button
                    size="sm"
                    variant={s4Repour ? 'accent' : 'outline'}
                    onClick={() => setS4Repour((v) => !v)}
                  >
                    {s4Repour ? '✓ ' : ''}完成后重铺顶/底层 {s4TargetNet.trim() || 'Vout_6V'} 铺铜
                  </Button>
                </div>

                <div className="stack-gap" />
                {s4Apply ? (
                  <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="success" variant="soft">
                      NetJP 改网 → {s4Apply.target_net}：过孔 {s4Apply.jp_vias_updated} 个，铺铜 {s4Apply.jp_polys_updated} 个
                    </Badge>
                    <Badge tone="success" variant="soft">
                      已删 {s4Apply.delete_net}：安装孔 {s4Apply.del_pads}、过孔 {s4Apply.del_vias}、铺铜 {s4Apply.del_polys}
                    </Badge>
                    {s4Apply.repoured > 0 && (
                      <Badge tone="accent" variant="soft">
                        已重铺 {s4Apply.repoured} 份顶/底层 {s4Apply.target_net} 铺铜
                      </Badge>
                    )}
                  </div>
                ) : s4Scan ? (
                  <>
                    <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                      <Badge tone="accent" variant="soft">
                        NetJP 匹配网络：{s4Scan.reassign.net_count} 个
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        待改网过孔：{s4Scan.reassign.vias} 个
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        待改网铺铜：{s4Scan.reassign.polygons} 个
                      </Badge>
                      <Badge tone="warning" variant="soft">
                        待删 {s4Scan.delete_net}：安装孔 {s4Scan.delete.pads} / 过孔 {s4Scan.delete.vias} / 铺铜 {s4Scan.delete.polygons}
                      </Badge>
                      <Badge tone={s4Scan.target_exists ? 'success' : 'danger'} variant="soft">
                        目标网络 {s4Scan.target_net}：{s4Scan.target_exists ? '存在' : '不存在'}
                      </Badge>
                    </div>

                    {s4Scan.delete.pad_details.length > 0 && (
                      <>
                        <span className="section-label">
                          待删除 {s4Scan.delete_net} 安装孔 (Pad) 明细（{s4Scan.delete.pad_details.length} 个）
                        </span>
                        <Table
                          label="待删安装孔"
                          columns={[
                            { key: 'name', header: '焊盘名' },
                            { key: 'layer', header: '层' },
                            { key: 'pos', header: '坐标 (mm)' },
                            { key: 'hole', header: '孔径 (mm)' },
                          ]}
                          data={s4Scan.delete.pad_details.map((p, idx) => ({
                            key: `${idx}`,
                            name: p.name,
                            layer: p.layer,
                            pos: `(${p.x_mm}, ${p.y_mm})`,
                            hole: `${p.hole_mm}`,
                          }))}
                          rowKey={(r) => r.key}
                          maxHeight={150}
                        />
                        <div className="stack-gap" />
                      </>
                    )}

                    <span className="section-label">
                      待改网 NetJP 网络明细（{s4Scan.reassign.breakdown.length} 个网络 → {s4Scan.target_net}）
                    </span>
                    <Table
                      label="NetJP 改网明细"
                      columns={[
                        { key: 'net', header: '源网络名' },
                        { key: 'vias', header: '过孔数' },
                        { key: 'polygons', header: '铺铜数' },
                        { key: 'target', header: '目标网络' },
                      ]}
                      data={s4Scan.reassign.breakdown.map((r) => ({
                        key: r.net,
                        net: r.net,
                        vias: String(r.vias),
                        polygons: String(r.polygons),
                        target: `→ ${s4Scan.target_net}`,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={320}
                      scroll
                    />
                  </>
                ) : (
                  <Text variant="caption" tone="subtle">
                    点击右上角「扫描预览」统计待改网的 NetJP 过孔/铺铜和待删除的 SGND 安装孔/过孔/铺铜，确认无误后点「执行第四步」。
                  </Text>
                )}
              </CardBody>
            </Card>
          </>
        )}

        {/* ==================== 步骤 5：清理多余网络 ==================== */}
        {step === 'step5' && (
          <>
            <Card>
              <CardHeader
                title="第五步：扫描全板网络并删除非保留网络"
                description="仅保留指定的核心网络（默认 Vout_6V、SWA、SWB、SGND），将其余所有网络从当前 PCB 删除"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onStep5Scan}
                      loading={busy === 's5scan'}
                      disabled={!!busy}
                    >
                      扫描所有网络
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onStep5Apply}
                      loading={busy === 's5apply'}
                      disabled={!!busy}
                    >
                      删除多余网络
                      {s5Scan ? `（${s5Scan.summary.delete} 个）` : ''}
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'minmax(260px, 1fr) auto',
                    gap: 12,
                    alignItems: 'end',
                  }}
                >
                  <div>
                    <span className="section-label">保留网络名单（逗号分隔，不区分大小写）</span>
                    <Input
                      size="sm"
                      value={s5KeepText}
                      onChange={setS5KeepText}
                      placeholder="Vout_6V, SWA, SWB, SGND"
                    />
                  </div>
                  <div>
                    <Button
                      size="sm"
                      variant={s5Force ? 'accent' : 'outline'}
                      onClick={() => setS5Force((v) => !v)}
                    >
                      {s5Force ? '✓ ' : ''}强制删除（含仍有对象的非保留网）
                    </Button>
                  </div>
                </div>

                <div className="stack-gap" />
                {s5Apply ? (
                  <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="success" variant="soft">
                      已删除网络：{s5Apply.deleted} 个
                    </Badge>
                    {s5Apply.skipped_connected > 0 && (
                      <Badge tone="warning" variant="soft">
                        跳过含连接对象：{s5Apply.skipped_connected} 个
                      </Badge>
                    )}
                    <Badge tone="accent" variant="soft">
                      当前剩余（{s5Apply.remaining_nets.length} 个）：{s5Apply.remaining_nets.join(', ') || '无'}
                    </Badge>
                  </div>
                ) : s5Scan ? (
                  <>
                    <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                      <Badge tone="neutral" variant="soft">
                        网络总数：{s5Scan.summary.total}
                      </Badge>
                      <Badge tone="success" variant="soft">
                        保留网络：{s5Scan.summary.keep} 个
                      </Badge>
                      <Badge tone="warning" variant="soft">
                        待删除网络：{s5Scan.summary.delete} 个（空网 {s5Scan.summary.delete_empty}，含对象 {s5Scan.summary.delete_with_objects}）
                      </Badge>
                      {s5Scan.missing_keep.length > 0 && (
                        <Badge tone="danger" variant="soft">
                          板上未找到：{s5Scan.missing_keep.join(', ')}
                        </Badge>
                      )}
                    </div>

                    <span className="section-label">
                      保留网络（{s5Scan.kept.length} 个）
                    </span>
                    <Table
                      label="保留网络"
                      columns={[
                        { key: 'net', header: '网络名' },
                        { key: 'objects', header: '关联铜皮/焊盘对象数' },
                        { key: 'action', header: '处理' },
                      ]}
                      data={s5Scan.kept.map((r) => ({
                        key: r.net,
                        net: r.net,
                        objects: String(r.objects),
                        action: '✓ 保留',
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={180}
                    />

                    <div className="stack-gap" />
                    <span className="section-label">
                      待删除网络（{s5Scan.to_delete.length} 个）
                    </span>
                    <Table
                      label="待删除网络"
                      columns={[
                        { key: 'seq', header: '#' },
                        { key: 'net', header: '网络名' },
                        { key: 'objects', header: '关联对象数' },
                        { key: 'action', header: '处理' },
                      ]}
                      data={s5Scan.to_delete.map((r, i) => ({
                        key: r.net,
                        seq: String(i + 1),
                        net: r.net,
                        objects: String(r.objects),
                        action: r.objects > 0 ? '⚠ 含对象（删除）' : '空网（删除）',
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={340}
                      scroll
                    />
                  </>
                ) : (
                  <Text variant="caption" tone="subtle">
                    点击右上角「扫描所有网络」查看当前板上的保留网络与待删除网络清单，确认后点「删除多余网络」。
                  </Text>
                )}
              </CardBody>
            </Card>
          </>
        )}

        {/* ==================== 步骤 6：8 组磁芯外形丝印框放 SGND 过孔 ==================== */}
        {step === 'step6' && (
          <>
            <Card>
              <CardHeader
                title="第六步：识别 8 组磁芯外形丝印框并放置 8 个 SGND 过孔"
                description="自动从丝印层（默认 TopOverlay）识别 8 组磁芯外形封闭丝印框并关联下磁芯孔，批量放置相同尺寸、层对与网络的 SGND 过孔（已存在位置自动跳过）"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={onStep6ReadVia}
                      loading={busy === 's6read'}
                      disabled={!!busy}
                    >
                      从选中过孔读取参数
                    </Button>
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onStep6Scan}
                      loading={busy === 's6scan'}
                      disabled={!!busy}
                    >
                      扫描 8 组磁芯丝印框
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onStep6Apply}
                      loading={busy === 's6apply'}
                      disabled={!!busy}
                    >
                      放置 SGND 过孔
                      {s6Scan ? `（待放 ${s6Scan.summary.pending} 个）` : ''}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={onStep6Delete}
                      loading={busy === 's6del'}
                      disabled={!!busy || (!!s6Scan && s6Scan.summary.exists === 0)}
                    >
                      批量删除已有过孔
                      {s6Scan && s6Scan.summary.exists > 0 ? `（${s6Scan.summary.exists} 个）` : ''}
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(165px, 1fr))',
                    gap: 12,
                  }}
                >
                  <div>
                    <span className="section-label">丝印层</span>
                    <Input size="sm" value={s6SilkLayer} onChange={setS6SilkLayer} placeholder="TopOverlay" />
                  </div>
                  <div>
                    <span className="section-label">过孔网络</span>
                    <Input size="sm" value={s6Net} onChange={setS6Net} placeholder="SGND" />
                  </div>
                  <div>
                    <span className="section-label">焊盘外径 (mil) · {fmtMm(s6SizeMil)}</span>
                    <Input size="sm" value={s6SizeMil} onChange={setS6SizeMil} placeholder="15.748" />
                  </div>
                  <div>
                    <span className="section-label">孔径 (mil) · {fmtMm(s6HoleMil)}</span>
                    <Input size="sm" value={s6HoleMil} onChange={setS6HoleMil} placeholder="11.811" />
                  </div>
                  <div>
                    <span className="section-label">起始层 (LowLayer)</span>
                    <Input size="sm" value={s6LowLayer} onChange={setS6LowLayer} placeholder="MidLayer1" />
                  </div>
                  <div>
                    <span className="section-label">终止层 (HighLayer)</span>
                    <Input size="sm" value={s6HighLayer} onChange={setS6HighLayer} placeholder="MidLayer16" />
                  </div>
                  <div>
                    <span className="section-label">X 偏移 (mil) · {fmtMm(s6DxMil)}</span>
                    <Input size="sm" value={s6DxMil} onChange={setS6DxMil} placeholder="8.0295" />
                  </div>
                  <div>
                    <span className="section-label">Y 偏移 (mil) · {fmtMm(s6DyMil)}</span>
                    <Input size="sm" value={s6DyMil} onChange={setS6DyMil} placeholder="9.0125" />
                  </div>
                </div>

                <div className="stack-gap" />
                <span className="section-label">过孔定位基准</span>
                <div className="btn-row" style={{ flexWrap: 'wrap' }}>
                  {S6_ANCHORS.map((a) => (
                    <Button
                      key={a.id}
                      size="sm"
                      variant={s6Anchor === a.id ? 'accent' : 'outline'}
                      onClick={() => {
                        setS6Anchor(a.id)
                        setS6DxMil(a.dx)
                        setS6DyMil(a.dy)
                        setS6Scan(null)
                      }}
                    >
                      {a.label}
                    </Button>
                  ))}
                </div>

                <div className="stack-gap" />
                {s6Apply ? (
                  <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="success" variant="soft">
                      新建过孔：{s6Apply.placed} 个
                    </Badge>
                    <Badge tone="neutral" variant="soft">
                      跳过已有：{s6Apply.skipped} 个
                    </Badge>
                    <Badge tone="accent" variant="soft">
                      总计到位：{s6Apply.total} 个
                    </Badge>
                  </div>
                ) : s6Scan ? (
                  <>
                    <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                      <Badge tone={s6Scan.summary.total === 8 ? 'success' : 'warning'} variant="soft">
                        识别磁芯丝印框：{s6Scan.summary.total} 组
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        待放置：{s6Scan.summary.pending} 个
                      </Badge>
                      <Badge tone="success" variant="soft">
                        已存在：{s6Scan.summary.exists} 个
                      </Badge>
                      <Badge tone={s6Scan.net_exists ? 'success' : 'danger'} variant="soft">
                        网络 {s6Scan.net}：{s6Scan.net_exists ? '存在' : '不存在'}
                      </Badge>
                    </div>
                    <Table
                      label="8 组磁芯过孔布置预览"
                      columns={[
                        { key: 'group', header: '组别' },
                        { key: 'frame_size', header: '丝印框尺寸 (mm)' },
                        { key: 'slot', header: '关联下磁芯孔' },
                        { key: 'pos_mm', header: '目标过孔 (mm)' },
                        { key: 'pos_mil', header: '目标过孔 (mil)' },
                        { key: 'status', header: '状态' },
                      ]}
                      data={s6Scan.targets.map((t) => ({
                        key: `${t.group}`,
                        group: `组 ${t.group}`,
                        frame_size: `${t.frame_size_mm[0]} × ${t.frame_size_mm[1]}`,
                        slot: t.slot_name,
                        pos_mm: `(${t.x_mm}, ${t.y_mm})`,
                        pos_mil: `(${t.x_mil}, ${t.y_mil})`,
                        status: t.status_label,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={340}
                      scroll
                    />
                  </>
                ) : (
                  <Text variant="caption" tone="subtle">
                    点击右上角「扫描 8 组磁芯丝印框」预览全部 8 处过孔坐标（或先在 PCB 中选中 1 个样板过孔再点「从选中过孔读取参数」），确认后点「放置 SGND 过孔」。
                  </Text>
                )}
              </CardBody>
            </Card>
          </>
        )}

        {/* ==================== 步骤 7：原边并联过孔 + 避让挖空 ==================== */}
        {step === 'step7' && (
          <>
            <Card>
              <CardHeader
                title="第七步：原边绕组并联过孔（8 个）与异组过孔避让挖空"
                description="实现两层原边绕组并联（默认 L3+L11 走外侧过孔对，L6+L14 走内侧过孔对）：① 打上 8 个并联通孔 → ② 在各层铺铜左端挖去不属于本并联层组过孔的铜 → ③ 重铺 8 块原边绕组"
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onStep7Scan}
                      loading={busy === 's7scan'}
                      disabled={!!busy}
                    >
                      扫描预览
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onStep7Apply}
                      loading={busy === 's7apply'}
                      disabled={!!busy}
                    >
                      执行第七步（打孔 + 挖空）
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={onStep7Reset}
                      loading={busy === 's7reset'}
                      disabled={!!busy}
                    >
                      还原（删孔 + 填平）
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
                    gap: 12,
                  }}
                >
                  <div>
                    <span className="section-label">并联层组 1（外侧过孔）</span>
                    <Input size="sm" value={s7Pair1} onChange={setS7Pair1} placeholder="MidLayer3, MidLayer11" />
                  </div>
                  <div>
                    <span className="section-label">并联层组 2（内侧过孔）</span>
                    <Input size="sm" value={s7Pair2} onChange={setS7Pair2} placeholder="MidLayer6, MidLayer14" />
                  </div>
                  <div>
                    <span className="section-label">上半区网络 / 下半区网络</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Input size="sm" value={s7NetTop} onChange={setS7NetTop} placeholder="SWA" />
                      <Input size="sm" value={s7NetBot} onChange={setS7NetBot} placeholder="SWB" />
                    </div>
                  </div>
                  <div>
                    <span className="section-label">焊盘 / 孔径 (mil) · {fmtMm(s7SizeMil)}</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Input size="sm" value={s7SizeMil} onChange={setS7SizeMil} placeholder="15.748" />
                      <Input size="sm" value={s7HoleMil} onChange={setS7HoleMil} placeholder="11.811" />
                    </div>
                  </div>
                  <div>
                    <span className="section-label">左端 X 偏移 (mil) · {fmtMm(s7XOffMil)}</span>
                    <Input size="sm" value={s7XOffMil} onChange={setS7XOffMil} placeholder="61.5" />
                  </div>
                  <div>
                    <span className="section-label">同对过孔 Y 间距 (mil) · {fmtMm(s7PitchMil)}</span>
                    <Input size="sm" value={s7PitchMil} onChange={setS7PitchMil} placeholder="29.7" />
                  </div>
                  <div>
                    <span className="section-label">避让半宽 (mil) · {fmtMm(s7ClearMil)}</span>
                    <Input size="sm" value={s7ClearMil} onChange={setS7ClearMil} placeholder="20" />
                  </div>
                  <div>
                    <span className="section-label">挖空内角倒角 (mil) · {fmtMm(s7ChamferMil)}</span>
                    <Input size="sm" value={s7ChamferMil} onChange={setS7ChamferMil} placeholder="10" />
                  </div>
                </div>

                <div className="stack-gap" />
                <div className="btn-row">
                  <Button
                    size="sm"
                    variant={s7Repour ? 'accent' : 'outline'}
                    onClick={() => setS7Repour((v) => !v)}
                  >
                    {s7Repour ? '✓ ' : ''}挖空重建后立即 Repour 8 块原边铺铜
                  </Button>
                </div>

                <div className="stack-gap" />
                {s7Apply ? (
                  <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="success" variant="soft">
                      过孔：新建 {s7Apply.vias_placed} / 跳过 {s7Apply.vias_skipped}
                    </Badge>
                    <Badge tone="success" variant="soft">
                      铺铜挖空：重建 {s7Apply.cuts_applied} 块 / 跳过 {s7Apply.cuts_skipped} 块
                    </Badge>
                    <Badge tone="accent" variant="soft">
                      已重铺：{s7Apply.repoured} 块（耗时 {s7Apply.seconds} s）
                    </Badge>
                  </div>
                ) : s7Scan ? (
                  <>
                    <div className="btn-row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                      <Badge tone="accent" variant="soft">
                        待放过孔：{s7Scan.summary.vias_pending} / {s7Scan.summary.vias_total}
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        待挖空铺铜：{s7Scan.summary.cuts_pending} / {s7Scan.summary.cuts_total}
                      </Badge>
                      <Badge tone="success" variant="soft">
                        已存在/已避让：过孔 {s7Scan.summary.vias_exists}，铺铜 {s7Scan.summary.cuts_exists}
                      </Badge>
                    </div>

                    <span className="section-label">8 个原边并联过孔规划</span>
                    <Table
                      label="原边并联过孔"
                      columns={[
                        { key: 'seq', header: '#' },
                        { key: 'net', header: '网络' },
                        { key: 'pair', header: '所属并联层组' },
                        { key: 'pos_mm', header: '坐标 (mm)' },
                        { key: 'pos_mil', header: '坐标 (mil)' },
                        { key: 'status', header: '状态' },
                      ]}
                      data={s7Scan.vias.map((v) => ({
                        key: `${v.seq}`,
                        seq: String(v.seq),
                        net: v.net,
                        pair: v.pair_label,
                        pos_mm: `(${v.x_mm}, ${v.y_mm})`,
                        pos_mil: `(${v.x_mil}, ${v.y_mil})`,
                        status: v.status_label,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={260}
                      scroll
                    />

                    <div className="stack-gap" />
                    <span className="section-label">8 块原边绕组铺铜避让挖空规划</span>
                    <Table
                      label="避让挖空规划"
                      columns={[
                        { key: 'layer', header: '层' },
                        { key: 'net', header: '网络' },
                        { key: 'pair', header: '本层并联组' },
                        { key: 'avoid', header: '避让异组过孔' },
                        { key: 'side', header: '挖空方向' },
                        { key: 'vtx', header: '顶点数变化' },
                        { key: 'area', header: '挖空面积 (mm²)' },
                        { key: 'status', header: '状态' },
                      ]}
                      data={s7Scan.cuts.map((c) => ({
                        key: `${c.layer}_${c.net}`,
                        layer: c.layer,
                        net: c.net,
                        pair: c.pair_label,
                        avoid: c.avoid_label,
                        side: c.open_side,
                        vtx: `${c.orig_vertices} → ${c.new_vertices}`,
                        area: String(c.cut_area_mm2),
                        status: c.status_label,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={280}
                      scroll
                    />
                  </>
                ) : (
                  <Text variant="caption" tone="subtle">
                    点击右上角「扫描预览」查看 8 个并联过孔坐标与 8 块原边铺铜的避让挖空方案，确认后点「执行第七步（打孔 + 挖空）」一键跑完。
                  </Text>
                )}
              </CardBody>
            </Card>
          </>
        )}

        {/* 公共操作日志 */}
        <Card>
          <CardHeader title="操作记录" description="各步骤读取、校验与执行日志" />
          <CardBody>
            <LogPanel lines={log} onClear={() => setLog([])} />
          </CardBody>
        </Card>
      </div>
    </Page>
  )
}

import { useMemo, useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Grid,
  NumberInput,
  Segmented,
  Select,
  Stat,
  Switch,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'

type Edge = 'top' | 'bottom' | 'left' | 'right'
type Shape = 'chamfer45' | 'rect' | 'flatten'
type Busy = '' | 'read' | 'calc' | 'apply'

type Pt = [number, number]

type PreviewData = {
  bounds_mil: [number, number, number, number]
  edge_bbox_mil?: [number, number, number, number]
  old_outline: Pt[]
  old_copper: Pt[]
  new_outline: Pt[] | null
}

type EdgeCount = { notches: number; corners: number }

type ReadRes = {
  ok: boolean
  token: string
  pour: {
    name: string
    net: string
    layer: string
    bounds_mil: [number, number, number, number]
    outline_vertices: number
    copper_vertices: number
    copper_pieces: number
    copper_area_mm2: number
  }
  edge_summary: Record<Edge, EdgeCount>
  suggested_edge: Edge
  preview: PreviewData
  lines: string[]
}

type NotchRow = {
  index: number
  kind: string
  span_start_mil: number
  span_end_mil: number
  width_mil: number
  depth_mil: number
  c_bot_mil: number
}

type CalcRes = {
  ok: boolean
  token: string
  edge: Edge
  shape: Shape
  raw_notch_count: number
  merged_notch_count: number
  corner_count: number
  old_vertex_count: number
  new_vertex_count: number
  extra_cut_mm2?: number
  area_retention_pct?: number
  notches: NotchRow[]
  preview: PreviewData
  lines: string[]
}

type ApplyRes = {
  ok: boolean
  name: string
  net: string
  layer: string
  vertices: number
  copper_vertices_before: number
  copper_vertices_after: number
  copper_pieces: number
  copper_area_mm2_before: number
  copper_area_mm2_after: number
  repoured: boolean
  lines: string[]
}

const EDGE_LABELS: Record<Edge, string> = {
  top: '上边缘',
  bottom: '下边缘',
  left: '左边缘',
  right: '右边缘',
}

const SHAPE_LABELS: Record<Shape, string> = {
  chamfer45: '45° 倒角梯形（无尖角）',
  rect: '纯直角矩形（90° 阶梯）',
  flatten: '整体削边拉平',
}

function toSvgPoints(pts: Pt[] | null | undefined, yFlip: number): string {
  if (!pts || pts.length === 0) return ''
  return pts.map(([x, y]) => `${x.toFixed(2)},${(yFlip - y).toFixed(2)}`).join(' ')
}

function PourPreviewSvg({
  preview,
  viewMode,
  zoom,
}: {
  preview: PreviewData
  viewMode: 'full' | 'edge'
  zoom: number
}) {
  const { viewBox, strokeUnit, yFlip, aspect } = useMemo(() => {
    const bb =
      viewMode === 'edge' && preview.edge_bbox_mil
        ? preview.edge_bbox_mil
        : preview.bounds_mil
    const [x0, y0, x1, y1] = bb
    const w = Math.max(10, x1 - x0)
    const h = Math.max(10, y1 - y0)
    const padX = w * 0.02
    const padY = h * 0.08
    const vx = x0 - padX
    const vy = y0 - padY
    const vw = w + padX * 2
    const vh = h + padY * 2
    const flip = y0 + y1
    // In flipped coordinates: y_svg = flip - y_pcb, so [y0 - padY, y1 + padY] maps to [y0 - padY, y1 + padY]
    return {
      viewBox: `${vx.toFixed(2)} ${vy.toFixed(2)} ${vw.toFixed(2)} ${vh.toFixed(2)}`,
      strokeUnit: Math.max(vw, vh) / 900,
      yFlip: flip,
      aspect: vw / vh,
    }
  }, [preview, viewMode])

  const oldOutlineStr = useMemo(
    () => toSvgPoints(preview.old_outline, yFlip),
    [preview.old_outline, yFlip],
  )
  const oldCopperStr = useMemo(
    () => toSvgPoints(preview.old_copper, yFlip),
    [preview.old_copper, yFlip],
  )
  const newOutlineStr = useMemo(
    () => toSvgPoints(preview.new_outline, yFlip),
    [preview.new_outline, yFlip],
  )

  const svgWidthPct = Math.round(zoom * 100)
  const svgHeightPx = Math.min(340, Math.max(180, Math.round(760 / Math.max(1.5, Math.min(aspect, 6)))))

  return (
    <div
      style={{
        width: '100%',
        overflowX: 'auto',
        background: 'var(--ok-well)',
        border: '1px solid var(--ok-line)',
        borderRadius: 'var(--ok-r-2)',
        padding: 8,
        boxSizing: 'border-box',
      }}
    >
      <svg
        viewBox={viewBox}
        preserveAspectRatio="xMidYMid meet"
        style={{
          width: `${svgWidthPct}%`,
          minWidth: '100%',
          height: svgHeightPx,
          display: 'block',
        }}
      >
        {oldCopperStr && (
          <polygon
            points={oldCopperStr}
            fill="rgba(234, 88, 12, 0.22)"
            stroke="#ea580c"
            strokeWidth={strokeUnit * 1.1}
            strokeLinejoin="round"
          />
        )}
        {oldOutlineStr && (
          <polygon
            points={oldOutlineStr}
            fill="none"
            stroke="#3b82f6"
            strokeWidth={strokeUnit * 1.0}
            strokeDasharray={`${strokeUnit * 4} ${strokeUnit * 3}`}
          />
        )}
        {newOutlineStr && (
          <polygon
            points={newOutlineStr}
            fill="rgba(22, 163, 74, 0.24)"
            stroke="#16a34a"
            strokeWidth={strokeUnit * 1.8}
            strokeLinejoin="round"
          />
        )}
      </svg>
    </div>
  )
}

export default function PourAvoidPanel({
  setStatus,
  setStatusError,
}: Pick<PageProps, 'setStatus' | 'setStatusError'>) {
  const [busy, setBusy] = useState<Busy>('')
  const [log, setLog] = useState<string[]>([])

  const [readData, setReadData] = useState<ReadRes | null>(null)
  const [calcData, setCalcData] = useState<CalcRes | null>(null)

  const [edge, setEdge] = useState<Edge>('top')
  const [shape, setShape] = useState<Shape>('chamfer45')
  const [marginMil, setMarginMil] = useState<number>(1.0)
  const [cTopMil, setCTopMil] = useState<number>(5)
  const [cBotMil, setCBotMil] = useState<number>(60)
  const [mergeGapMil, setMergeGapMil] = useState<number>(15)
  const [includeCorners, setIncludeCorners] = useState<boolean>(true)

  const [viewMode, setViewMode] = useState<'full' | 'edge'>('full')
  const [zoom, setZoom] = useState<number>(1)

  const onRead = async () => {
    setBusy('read')
    setStatus('正在读取当前选中铺铜 …')
    try {
      const r = await api.post<ReadRes>('/api/sympour/avoid/read')
      setReadData(r)
      setCalcData(null)
      setEdge(r.suggested_edge || 'top')
      setViewMode('full')
      setZoom(1)
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `已读取铺铜 ${r.pour.name}（${r.pour.layer} / ${r.pour.net || '无网络'}）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 读取失败：${msg}`])
      setStatusError(msg)
      toast.danger(`读取失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onCalculate = async () => {
    if (!readData) return
    setBusy('calc')
    setStatus('正在根据避让包络计算规则新外形 …')
    try {
      const r = await api.post<CalcRes>('/api/sympour/avoid/calculate', {
        token: readData.token,
        edge,
        shape,
        margin_mil: marginMil,
        c_top_mil: cTopMil,
        c_bot_mil: cBotMil,
        merge_gap_mil: mergeGapMil,
        include_corners: includeCorners,
      })
      setCalcData(r)
      setViewMode('edge')
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `计算完成：${r.raw_notch_count} → ${r.merged_notch_count} 处缺口，新外框 ${r.new_vertex_count} 顶点`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 计算失败：${msg}`])
      setStatusError(msg)
      toast.danger(`计算失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onApply = async () => {
    if (!readData || !calcData) return
    const ok = await confirm({
      title: '应用铺铜避让外形',
      description:
        `将用新计算的 ${calcData.new_vertex_count} 顶点规则外框替换铺铜 ${readData.pour.name}（${readData.pour.layer} / ${readData.pour.net || '无网络'}），` +
        '并还原原铺铜属性后重新灌铜（Repour）。\n' +
        '此操作会直接修改当前 PCB，是否继续？',
      confirmText: '确认操作',
    })
    if (!ok) return

    setBusy('apply')
    setStatus('正在写入新铺铜外形并重新灌铜 …')
    try {
      const r = await api.post<ApplyRes>('/api/sympour/avoid/apply', {
        token: calcData.token,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `修改完成：${r.name} 灌铜顶点 ${r.copper_vertices_before} → ${r.copper_vertices_after}`
      setStatus(msg)
      toast.success(msg)
      setReadData(null)
      setCalcData(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 操作失败：${msg}`])
      setStatusError(msg)
      toast.danger(`操作失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const activePreview = calcData?.preview || readData?.preview || null

  const edgeOptions = (['top', 'bottom', 'left', 'right'] as Edge[]).map((e) => {
    const c = readData?.edge_summary?.[e]
    const extra =
      c && (c.notches > 0 || c.corners > 0)
        ? `（检测到 ${c.notches} 缺口${c.corners ? ` + ${c.corners} 角` : ''}）`
        : ''
    return { value: e, label: `${EDGE_LABELS[e]}${extra}` }
  })

  return (
    <div className="pg-col">
      <div className="pg-grid pg-grid--2">
        <div className="pg-col">
          <Card>
            <CardHeader
              title="铺铜避让调整"
              description="读取选中铺铜的自动避让轮廓，生成规则几何外框供核对后再写入 PCB"
              actions={
                <div className="btn-row">
                  <Button
                    size="sm"
                    variant="soft"
                    onClick={onRead}
                    loading={busy === 'read'}
                    disabled={!!busy}
                  >
                    读取铺铜
                  </Button>
                  <Button
                    size="sm"
                    variant="soft"
                    onClick={onCalculate}
                    loading={busy === 'calc'}
                    disabled={!!busy || !readData}
                  >
                    计算
                  </Button>
                  <Button
                    size="sm"
                    variant="accent"
                    onClick={onApply}
                    loading={busy === 'apply'}
                    disabled={!!busy || !calcData}
                  >
                    操作
                  </Button>
                </div>
              }
            />
            <CardBody>
              <Text variant="caption" tone="subtle" className="hint-text">
                1. 在 Altium PCB 中只选中 1 块已灌铜的 <b>Polygon 铺铜</b>，点击「读取铺铜」；
                2. 调整避让边与倒角参数，点击「计算」在右侧预览新多边形外形；
                3. 核对无误后点击「操作」正式修改 PCB 并重新灌铜。
              </Text>

              <div className="stack-gap" />
              <Grid minItemWidth={160} gap={3}>
                <Field label="避让所在边">
                  <Select
                    value={edge}
                    options={edgeOptions}
                    disabled={!!busy}
                    onChange={(v) => {
                      setEdge(v as Edge)
                      setCalcData(null)
                    }}
                  />
                </Field>
                <Field label="规则几何形状">
                  <Select
                    value={shape}
                    options={[
                      { value: 'chamfer45', label: SHAPE_LABELS.chamfer45 },
                      { value: 'rect', label: SHAPE_LABELS.rect },
                      { value: 'flatten', label: SHAPE_LABELS.flatten },
                    ]}
                    disabled={!!busy}
                    onChange={(v) => {
                      setShape(v as Shape)
                      setCalcData(null)
                    }}
                  />
                </Field>
              </Grid>

              <div className="stack-gap" />
              <Grid minItemWidth={130} gap={3}>
                <Field label="安全余量 (mil)" hint="外扩避免残留圆弧">
                  <NumberInput
                    value={marginMil}
                    min={0}
                    max={50}
                    step={0.5}
                    precision={1}
                    disabled={!!busy}
                    onChange={(v) => {
                      if (v !== undefined) setMarginMil(v)
                    }}
                  />
                </Field>
                <Field label="窄铜指合并 (mil)" hint="0 表示不合并">
                  <NumberInput
                    value={mergeGapMil}
                    min={0}
                    max={300}
                    step={5}
                    precision={1}
                    disabled={!!busy}
                    onChange={(v) => {
                      if (v !== undefined) setMergeGapMil(v)
                    }}
                  />
                </Field>
                {shape === 'chamfer45' && (
                  <>
                    <Field label="入口倒角 (mil)" hint="外角 45° 倒角">
                      <NumberInput
                        value={cTopMil}
                        min={0}
                        max={60}
                        step={2}
                        precision={1}
                        disabled={!!busy}
                        onChange={(v) => {
                          if (v !== undefined) setCTopMil(v)
                        }}
                      />
                    </Field>
                    <Field label="内角倒角上限 (mil)" hint="自动贴合斜边/圆弧">
                      <NumberInput
                        value={cBotMil}
                        min={0}
                        max={200}
                        step={5}
                        precision={1}
                        disabled={!!busy}
                        onChange={(v) => {
                          if (v !== undefined) setCBotMil(v)
                        }}
                      />
                    </Field>
                  </>
                )}
                <Field label="同步规整角部缺口" hint="处理两端弧形缺口">
                  <Switch
                    checked={includeCorners}
                    disabled={!!busy}
                    onChange={(checked) => {
                      setIncludeCorners(checked)
                      setCalcData(null)
                    }}
                  />
                </Field>
              </Grid>

              {readData && (
                <>
                  <div className="stack-gap" />
                  <Grid minItemWidth={120} gap={3}>
                    <Stat variant="card" label="铺铜名称" value={readData.pour.name || '—'} />
                    <Stat variant="card" label="网络" value={readData.pour.net || '—'} />
                    <Stat variant="card" label="层" value={readData.pour.layer} />
                    <Stat
                      variant="card"
                      label="外框顶点"
                      value={
                        calcData
                          ? `${readData.pour.outline_vertices} → ${calcData.new_vertex_count}`
                          : String(readData.pour.outline_vertices)
                      }
                    />
                    <Stat
                      variant="card"
                      label="当前灌铜顶点"
                      value={String(readData.pour.copper_vertices)}
                    />
                    <Stat
                      variant="card"
                      label="当前面积 (mm²)"
                      value={String(readData.pour.copper_area_mm2)}
                    />
                  </Grid>
                </>
              )}
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="操作记录" description="读取、计算和写入 PCB 的执行日志" />
            <CardBody>
              <LogPanel lines={log} onClear={() => setLog([])} />
            </CardBody>
          </Card>
        </div>

        <div className="pg-col">
          <Card>
            <CardHeader
              title="多边形外形预览（Check）"
              description={
                calcData
                  ? `蓝虚线=原外框，橙色=原自动避让铜皮，绿色=新计算外框（${calcData.new_vertex_count} 顶点）`
                  : '蓝虚线=原外框，橙色=当前自动避让铜皮；点击「计算」生成绿色新外框'
              }
              actions={
                activePreview ? (
                  <div className="btn-row">
                    <Segmented
                      value={viewMode}
                      options={[
                        { value: 'full', label: '全图' },
                        { value: 'edge', label: '目标边放大' },
                      ]}
                      onChange={(v) => setViewMode(v as 'full' | 'edge')}
                    />
                    <Segmented
                      value={String(zoom)}
                      options={[
                        { value: '1', label: '1×' },
                        { value: '2', label: '2×' },
                        { value: '4', label: '4×' },
                      ]}
                      onChange={(v) => setZoom(Number(v))}
                    />
                  </div>
                ) : undefined
              }
            />
            <CardBody>
              {activePreview ? (
                <>
                  <PourPreviewSvg preview={activePreview} viewMode={viewMode} zoom={zoom} />
                  {calcData && (
                    <>
                      <div className="stack-gap" />
                      <Grid minItemWidth={120} gap={3}>
                        <Stat
                          variant="card"
                          label="缺口数（原 → 新）"
                          value={`${calcData.raw_notch_count} → ${calcData.merged_notch_count}`}
                        />
                        <Stat
                          variant="card"
                          label="角部规整"
                          value={String(calcData.corner_count)}
                        />
                        <Stat
                          variant="card"
                          label="新外框顶点"
                          value={String(calcData.new_vertex_count)}
                        />
                        {calcData.extra_cut_mm2 !== undefined && (
                          <Stat
                            variant="card"
                            label="额外削铜 / 面积保留"
                            value={`${calcData.extra_cut_mm2} mm² (${calcData.area_retention_pct ?? 100}%)`}
                          />
                        )}
                      </Grid>
                    </>
                  )}
                </>
              ) : (
                <Text variant="caption" tone="subtle">
                  请先在 Altium 中选中一块铺铜，然后点击「读取铺铜」查看当前轮廓与自动避让区域。
                </Text>
              )}
            </CardBody>
          </Card>

          {calcData && calcData.notches.length > 0 && (
            <Card>
              <CardHeader
                title={`规整缺口明细（共 ${calcData.notches.length} 处）`}
                description="核对各处缺口的范围、宽度、深度及底部 45° 倒角尺寸（单位：mil）"
              />
              <CardBody>
                <Table
                  label="规整缺口明细"
                  data={calcData.notches.map((r) => ({
                    key: `${r.kind}-${r.index}`,
                    index: r.index,
                    kind: r.kind,
                    span: `${r.span_start_mil} ~ ${r.span_end_mil}`,
                    width: r.width_mil,
                    depth: r.depth_mil,
                    cbot: r.c_bot_mil,
                  }))}
                  rowKey={(r) => r.key}
                  maxHeight={260}
                  scroll
                  columns={[
                    { key: 'index', header: '#', width: 46 },
                    { key: 'kind', header: '类型', width: 84 },
                    { key: 'span', header: '范围 (mil)' },
                    { key: 'width', header: '宽', width: 72 },
                    { key: 'depth', header: '深', width: 72 },
                    { key: 'cbot', header: '内角倒角', width: 78 },
                  ]}
                />
              </CardBody>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}

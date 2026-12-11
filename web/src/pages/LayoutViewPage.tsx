import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Grid,
  Page,
  PageHeader,
  Segmented,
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

interface LayoutComponent {
  designator: string
  comment: string
  footprint: string
  layer: string
  x: number
  y: number
  rotation: number
  bbox: number[] | null
  is_busbar?: boolean
  bar_name?: string
  is_qc?: boolean
  qc_block?: string
  is_driver?: boolean
  driver_block?: string
}

interface LayoutData {
  scanned: boolean
  board_name?: string
  board_path?: string
  width?: number
  height?: number
  bbox?: number[]
  outline?: number[][]
  components?: LayoutComponent[]
  component_count?: number
  overlay?: Array<{ type?: string; x1?: number; y1?: number; x2?: number; y2?: number;
    points?: number[][]; width: number; busbar?: string; group?: string }>
  overlay_count?: number
  mounts?: { name: string; layer: string; x: number; y: number; hole: number; outer: number;
             between?: string; pack?: string }[]
  mount_count?: number
  busbars?: { name: string; x1: number; y1: number; x2: number; y2: number }[]
  busbar_count?: number
  copper_bars?: { name: string; x: number; y: number;
                  top_designator: string; bottom_designator: string }[]
  copper_bar_count?: number
  qc_blocks?: { name: string; count: number; mos: number; resistors: number;
                capacitors: number; bbox: number[]; components?: string[] }[]
  qc_block_counts?: Record<string, number>
  group_counts?: Record<string, number>
  imported_source?: string
  lines?: string[]
}

interface LayoutDiffOverlayItem {
  type: 'line' | 'arc'
  x1?: number
  y1?: number
  x2?: number
  y2?: number
  cx?: number
  cy?: number
  r?: number
  a1?: number
  a2?: number
  tag?: string
}

interface LayoutCompMove {
  designator: string
  old_layer?: string
  new_layer?: string
  old_x: number
  old_y: number
  new_x: number
  new_y: number
  dx: number
  dy: number
  block?: string
}

interface LayoutMountMove {
  name?: string
  hole: number
  old_x: number
  old_y: number
  new_x: number
  new_y: number
  dx?: number
  dy?: number
  between?: string
}

interface LayoutDiffData {
  ok: boolean
  board_name: string
  board_path: string
  warnings: string[]
  summary: {
    comp_move: number
    comp_unchanged: number
    comp_missing: number
    overlay_del_tracks: number
    overlay_del_arcs: number
    overlay_add_tracks: number
    overlay_add_arcs: number
    overlay_unchanged: number
    mount_move: number
  }
  comp_moves: LayoutCompMove[]
  comp_missing: string[]
  mount_moves: LayoutMountMove[]
  preview: {
    del_overlay: LayoutDiffOverlayItem[]
    add_overlay: LayoutDiffOverlayItem[]
    comp_moves: LayoutCompMove[]
    mount_moves: LayoutMountMove[]
  }
  lines: string[]
}

interface LayoutApplyRes {
  ok: boolean
  stats: {
    comp_moved: number
    comp_failed: number
    overlay_deleted_tracks: number
    overlay_deleted_arcs: number
    overlay_delete_failed: number
    overlay_added_tracks: number
    overlay_added_arcs: number
    overlay_add_failed: number
    mounts_moved: number
    mounts_failed: number
  }
  diff: LayoutDiffData
  lines: string[]
}

interface View {
  scale: number
  ox: number
  oy: number
}

const LAYER_COLORS: Record<string, string> = {
  TopLayer: '#2563EB',
  BottomLayer: '#059669',
  MultiLayer: '#D97706',
}

const PACKS = ['G_A', 'G_B', 'G_C', 'G_D'] as const
type PackName = typeof PACKS[number]

const packForGroup = (group: number): PackName =>
  PACKS[Math.floor((group - 1) / 2)]

const packForQcBlock = (name: string): PackName =>
  packForGroup(Number(name.replace('组', '').replace('上', '').replace('下', '')))

const packForDriverBlock = (name: string): PackName =>
  PACKS.find((pack) => name.startsWith(pack)) || 'G_A'

const packForMount = (m: { between?: string; pack?: string }): PackName | '' => {
  if (m.pack && (PACKS as readonly string[]).includes(m.pack)) return m.pack as PackName
  if (m.between === '组3/组4') return 'G_B'
  if (m.between === '组5/组6') return 'G_C'
  return ''
}


export default function LayoutViewPage({ setStatus, setStatusError, active }: PageProps) {
  const [data, setData] = useState<LayoutData | null>(null)
  const [layer, setLayer] = useState<'all' | 'TOP' | 'BOTTOM'>('all')
  const [labels, setLabels] = useState(false)
  const [showBusbars, setShowBusbars] = useState(true)
  const [showBusbarParts, setShowBusbarParts] = useState(true)
  const [showGroups, setShowGroups] = useState<Record<number, boolean>>({})
  const [showMountG34, setShowMountG34] = useState<boolean>(true)
  const [showDriverBlocks, setShowDriverBlocks] = useState<Record<string, boolean>>({})
  const [showMountG56, setShowMountG56] = useState<boolean>(true)
  const [showQcBlocks, setShowQcBlocks] = useState<Record<string, boolean>>({})
  const [showPacks, setShowPacks] = useState<Partial<Record<PackName, boolean>>>({})
  const [showAllElements, setShowAllElements] = useState<boolean>(true)
  // 只看组外形：只画 组1~组8 的 TopOverlay 轮廓（无器件的板子用）
  const [onlyGroups, setOnlyGroups] = useState(false)
  const [busy, setBusy] = useState(false)

  const [importedName, setImportedName] = useState<string>('')
  const [diffData, setDiffData] = useState<LayoutDiffData | null>(null)
  const [showDiff, setShowDiff] = useState<boolean>(true)
  const [syncBusy, setSyncBusy] = useState<'' | 'diff' | 'apply'>('')
  const [applyComponents, setApplyComponents] = useState<boolean>(true)
  const [applyOverlay, setApplyOverlay] = useState<boolean>(true)
  const [applyMounts, setApplyMounts] = useState<boolean>(true)
  const [syncLog, setSyncLog] = useState<string[]>([])

  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const viewRef = useRef<View>({ scale: 1, ox: 0, oy: 0 })
  const dragRef = useRef<{ x: number; y: number; ox: number; oy: number } | null>(null)
  const fileRef = useRef<HTMLInputElement | null>(null)
  const fittedRef = useRef(false)

  const loadLayout = useCallback(async () => {
    try {
      const r = await api.get<LayoutData>('/api/layout')
      setData(r)
      fittedRef.current = false
    } catch (e) {
      setStatusError(errText(e))
    }
  }, [setStatusError])

  useEffect(() => {
    if (active) void loadLayout()
  }, [active, loadLayout])

  const bboxOf = useCallback((d: LayoutData) => {
    if (d.outline && d.outline.length >= 3) {
      const xs = d.outline.map((p) => p[0])
      const ys = d.outline.map((p) => p[1])
      return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] as const
    }
    if (d.bbox && d.bbox.length === 4) return d.bbox as unknown as readonly number[]
    return [0, 0, 100, 100] as const
  }, [])

  const draw = useCallback(() => {
    const canvas = canvasRef.current
    const d = data
    if (!canvas || !d?.outline?.length) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const cssW = canvas.clientWidth || 900
    const cssH = canvas.clientHeight || 520
    const dpr = window.devicePixelRatio || 1
    if (canvas.width !== Math.round(cssW * dpr) || canvas.height !== Math.round(cssH * dpr)) {
      canvas.width = Math.round(cssW * dpr)
      canvas.height = Math.round(cssH * dpr)
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, cssW, cssH)

    const [minX, minY, maxX, maxY] = bboxOf(d)
    const bw = Math.max(maxX - minX, 1e-3)
    const bh = Math.max(maxY - minY, 1e-3)
    const pad = 18
    if (!fittedRef.current) {
      const s = Math.min((cssW - pad * 2) / bw, (cssH - pad * 2) / bh)
      viewRef.current = {
        scale: s,
        ox: cssW / 2 - ((minX + maxX) / 2) * s,
        oy: cssH / 2 + ((minY + maxY) / 2) * s,
      }
      fittedRef.current = true
    }
    const { scale, ox, oy } = viewRef.current
    const X = (x: number) => x * scale + ox
    const Y = (y: number) => oy - y * scale

    ctx.fillStyle = 'rgba(148,163,184,0.06)'
    ctx.fillRect(0, 0, cssW, cssH)

    if (d.outline && d.outline.length >= 3) {
      ctx.beginPath()
      d.outline.forEach(([x, y], i) => (i ? ctx.lineTo(X(x), Y(y)) : ctx.moveTo(X(x), Y(y))))
      ctx.closePath()
      ctx.fillStyle = 'rgba(37,99,235,0.05)'
      ctx.fill()
      ctx.strokeStyle = 'rgba(100,116,139,0.85)'
      ctx.lineWidth = 1.2
      ctx.stroke()
    }

    const showTop = layer !== 'BOTTOM'
    const showBottom = layer !== 'TOP'
    ;(d.components ?? []).forEach((c) => {
      if (onlyGroups) return
      const componentPack = c.is_qc && c.qc_block
        ? packForQcBlock(c.qc_block)
        : c.is_driver && c.driver_block ? packForDriverBlock(c.driver_block) : ''
      if (componentPack && showPacks[componentPack] === false) return
      if (c.is_qc && c.qc_block && (!showAllElements || showQcBlocks[c.qc_block] === false)) return
      if (c.is_driver && c.driver_block && (!showAllElements || showDriverBlocks[c.driver_block] === false)) return
      if (c.is_busbar && (!showAllElements || !showBusbarParts)) return
      if (c.layer === 'TopLayer' && !showTop) return
      if (c.layer === 'BottomLayer' && !showBottom) return
      const box = c.bbox
      if (!box || box.length !== 4) return
      const [x0, y0, x1, y1] = box
      const color = c.is_busbar ? '#7C3AED' : (LAYER_COLORS[c.layer] || '#94a3b8')
      ctx.fillStyle = color + '33'
      ctx.strokeStyle = color + 'AA'
      ctx.lineWidth = 0.7
      ctx.fillRect(X(x0), Y(y1), (x1 - x0) * scale, (y1 - y0) * scale)
      ctx.strokeRect(X(x0), Y(y1), (x1 - x0) * scale, (y1 - y0) * scale)
    })

    ;(d.overlay ?? []).forEach((o) => {
      const groupNum = o.group ? Number(o.group.replace('组', '')) : 0
      const overlayPack = groupNum ? packForGroup(groupNum) : ''
      if (overlayPack && showPacks[overlayPack] === false) return
      // 组外形不再依赖「全部显示」；只看组外形时，未归组的杂线也一并隐藏
      if (onlyGroups) {
        if (!groupNum || showGroups[groupNum] === false) return
      } else if (groupNum && showGroups[groupNum] === false) return
      if (o.busbar && (!showAllElements || !showBusbars)) return
      ctx.strokeStyle = 'rgba(217,119,6,0.9)'
      ctx.lineWidth = Math.max(0.6, o.width * scale)
      ctx.beginPath()
      if (o.points && o.points.length >= 2) {
        o.points.forEach(([px, py], i) => (i ? ctx.lineTo(X(px), Y(py)) : ctx.moveTo(X(px), Y(py))))
      } else if (o.x1 != null && o.y1 != null && o.x2 != null && o.y2 != null) {
        ctx.moveTo(X(o.x1), Y(o.y1))
        ctx.lineTo(X(o.x2), Y(o.y2))
      }
      ctx.stroke()
    })

    ;(d.mounts ?? []).forEach((m) => {
      if (onlyGroups) return
      const mountPack = packForMount(m)
      if (mountPack && showPacks[mountPack] === false) return
      if (m.between === '组3/组4' && (!showAllElements || !showMountG34)) return
      if (m.between === '组5/组6' && (!showAllElements || !showMountG56)) return
      const outerR = Math.max((m.outer * scale) / 2, 2)
      const innerR = Math.max((m.hole * scale) / 2, 0.8)
      ctx.beginPath()
      ctx.arc(X(m.x), Y(m.y), outerR, 0, Math.PI * 2)
      ctx.fillStyle = 'rgba(100,116,139,0.20)'
      ctx.fill()
      ctx.strokeStyle = 'rgba(71,85,105,0.9)'
      ctx.lineWidth = 1.2
      ctx.stroke()
      ctx.beginPath()
      ctx.arc(X(m.x), Y(m.y), innerR, 0, Math.PI * 2)
      ctx.fillStyle = 'rgba(15,23,42,0.9)'
      ctx.fill()
    })

    // Horizontal centerline spanning group 1 through group 8.
    const groupBoxes: Record<number, [number, number, number, number]> = {}
    ;(d.overlay ?? []).forEach((o) => {
      if (!o.group || o.busbar) return
      const n = Number(o.group.replace('组', ''))
      if (!n) return
      let box: [number, number, number, number] | null = null
      if (o.points && o.points.length) {
        const xs = o.points.map((p) => p[0])
        const ys = o.points.map((p) => p[1])
        box = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
      } else if (o.x1 != null && o.y1 != null && o.x2 != null && o.y2 != null) {
        box = [Math.min(o.x1, o.x2), Math.min(o.y1, o.y2),
          Math.max(o.x1, o.x2), Math.max(o.y1, o.y2)]
      }
      if (!box) return
      const prev = groupBoxes[n]
      groupBoxes[n] = prev
        ? [Math.min(prev[0], box[0]), Math.min(prev[1], box[1]),
          Math.max(prev[2], box[2]), Math.max(prev[3], box[3])]
        : box
    })
    if (groupBoxes[1] && groupBoxes[8]) {
      const all = [1, 2, 3, 4, 5, 6, 7, 8]
        .map((n) => groupBoxes[n])
        .filter(Boolean) as [number, number, number, number][]
      const cy = all.reduce((sum, b) => sum + (b[1] + b[3]) / 2, 0) / all.length
      const cx1 = groupBoxes[1][0]
      const cx2 = groupBoxes[8][2]
      ctx.save()
      ctx.setLineDash([9, 5])
      ctx.strokeStyle = 'rgba(225,29,72,0.9)'
      ctx.lineWidth = 1.4
      ctx.beginPath()
      ctx.moveTo(X(cx1), Y(cy))
      ctx.lineTo(X(cx2), Y(cy))
      ctx.stroke()
      ctx.setLineDash([])
      ctx.fillStyle = 'rgba(225,29,72,0.95)'
      ctx.font = 'bold 11px ui-monospace, monospace'
      ctx.fillText('中心线', X(cx2) - 36, Y(cy) - 6)
      ctx.restore()
    }

    if (showBusbarParts && showAllElements && !onlyGroups) {
      ctx.fillStyle = '#6D28D9'
      ctx.font = 'bold 12px ui-monospace, monospace'
      ;(d.copper_bars ?? []).forEach((bar) => {
        ctx.fillText(bar.name, X(bar.x) + 4, Y(bar.y) + 4)
      })
    }

    ;(d.qc_blocks ?? []).forEach((b) => {
      if (onlyGroups) return
      if (showPacks[packForQcBlock(b.name)] === false) return
      if (!showAllElements || showQcBlocks[b.name] === false) return
      if (!b.bbox || b.bbox.length !== 4) return
      ctx.fillStyle = '#0F766E'
      ctx.font = 'bold 12px ui-monospace, monospace'
      const [x1, y1, x2, y2] = b.bbox
      ctx.fillText(b.name, X((x1 + x2) / 2) - 16, Y((y1 + y2) / 2))
    })

    if (labels && scale > 3.5) {
      ctx.fillStyle = 'rgba(30,41,59,0.9)'
      ctx.font = '10px ui-monospace, monospace'
      ;(d.components ?? []).forEach((c) => {
        if (onlyGroups) return
        const componentPack = c.is_qc && c.qc_block
          ? packForQcBlock(c.qc_block)
          : c.is_driver && c.driver_block ? packForDriverBlock(c.driver_block) : ''
        if (componentPack && showPacks[componentPack] === false) return
        if (c.layer === 'TopLayer' && !showTop) return
        if (c.layer === 'BottomLayer' && !showBottom) return
        ctx.fillText(c.designator, X(c.x) + 3, Y(c.y) - 3)
      })
    }

    // Highlight PCB diff (red dashed = to delete, green = to add, magenta arrows = moved parts/mounts)
    if (showDiff && diffData?.preview) {
      const drawDiffOverlay = (items: LayoutDiffOverlayItem[], stroke: string, dash: number[], lw: number) => {
        if (!items.length) return
        ctx.save()
        ctx.strokeStyle = stroke
        ctx.lineWidth = lw
        ctx.setLineDash(dash)
        items.forEach((it) => {
          ctx.beginPath()
          if (it.type === 'line' && it.x1 != null && it.y1 != null && it.x2 != null && it.y2 != null) {
            ctx.moveTo(X(it.x1), Y(it.y1))
            ctx.lineTo(X(it.x2), Y(it.y2))
          } else if (it.type === 'arc' && it.cx != null && it.cy != null && it.r != null) {
            const a1 = it.a1 ?? 0
            const a2 = it.a2 ?? 360
            let span = ((a2 - a1) % 360 + 360) % 360
            if (span < 1e-3) span = 360
            const steps = Math.max(10, Math.round(span / 6))
            for (let i = 0; i <= steps; i++) {
              const rad = ((a1 + (span * i) / steps) * Math.PI) / 180
              const px = it.cx + it.r * Math.cos(rad)
              const py = it.cy + it.r * Math.sin(rad)
              if (i === 0) ctx.moveTo(X(px), Y(py))
              else ctx.lineTo(X(px), Y(py))
            }
          }
          ctx.stroke()
        })
        ctx.restore()
      }
      drawDiffOverlay(diffData.preview.del_overlay || [], 'rgba(239,68,68,0.95)', [6, 4], 2.0)
      drawDiffOverlay(diffData.preview.add_overlay || [], 'rgba(22,163,74,0.95)', [], 2.2)

      const moves = [
        ...(diffData.preview.comp_moves || []),
        ...(diffData.preview.mount_moves || []),
      ]
      if (moves.length) {
        ctx.save()
        ctx.strokeStyle = 'rgba(219,39,119,0.9)'
        ctx.fillStyle = 'rgba(219,39,119,0.9)'
        ctx.lineWidth = 1.6
        moves.forEach((m) => {
          const x1 = X(m.old_x)
          const y1 = Y(m.old_y)
          const x2 = X(m.new_x)
          const y2 = Y(m.new_y)
          ctx.beginPath()
          ctx.moveTo(x1, y1)
          ctx.lineTo(x2, y2)
          ctx.stroke()
          ctx.beginPath()
          ctx.arc(x2, y2, 3, 0, Math.PI * 2)
          ctx.fill()
        })
        ctx.restore()
      }
    }
  }, [data, layer, labels, showAllElements, showBusbars, showBusbarParts, showGroups, showMountG34, showMountG56, showQcBlocks, showDriverBlocks, showPacks, showDiff, diffData, bboxOf])

  useEffect(() => {
    if (!active) return
    const id = window.requestAnimationFrame(draw)
    return () => window.cancelAnimationFrame(id)
  }, [active, draw])

  const toBoard = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current!
    const rect = canvas.getBoundingClientRect()
    const px = e.clientX - rect.left
    const py = e.clientY - rect.top
    const { scale, ox, oy } = viewRef.current
    return [(px - ox) / scale, (oy - py) / scale] as const
  }

  const zoomAt = useCallback((px: number, py: number, deltaY: number) => {
    const v = viewRef.current
    const factor = deltaY < 0 ? 1.15 : 1 / 1.15
    const next = Math.min(Math.max(v.scale * factor, 0.2), 80)
    const k = next / v.scale
    viewRef.current = { scale: next, ox: px - (px - v.ox) * k, oy: py - (py - v.oy) * k }
    draw()
  }, [draw])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const handler = (e: WheelEvent) => {
      e.preventDefault()
      e.stopPropagation()
      const box = canvas.getBoundingClientRect()
      zoomAt(e.clientX - box.left, e.clientY - box.top, e.deltaY)
    }
    canvas.addEventListener('wheel', handler, { passive: false })
    return () => canvas.removeEventListener('wheel', handler)
  }, [zoomAt])

  const onDown = (e: React.MouseEvent<HTMLCanvasElement>) => {
    dragRef.current = { x: e.clientX, y: e.clientY, ...viewRef.current }
  }

  const onMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current
    if (!drag) return
    viewRef.current = {
      scale: viewRef.current.scale,
      ox: drag.ox + (e.clientX - drag.x),
      oy: drag.oy + (e.clientY - drag.y),
    }
    draw()
  }

  const onUp = () => {
    dragRef.current = null
  }

  const onImport = async () => {
    try {
      const d = await api.post<{ path: string; canceled: boolean }>('/api/dialog/file', {
        kind: 'html',
        title: '选择板框 HTML',
        dir: 'E:/BaiduSync/BaiduSyncdisk/Obsidian/AI_obsidian/30_HTML/VPDB_A4_板框外形',
      })
      if (d.canceled || !d.path) return
      const r = await api.post<LayoutData>('/api/layout/outline', { path: d.path })
      setData(r)
      fittedRef.current = false
      setStatus(`已导入板框：${d.path}`)
      toast.success('板框已更新')
    } catch (e) {
      const msg = errText(e)
      setStatusError(msg)
      toast.danger(msg)
    }
  }

  const toggleAllElements = () => {
    const next = !showAllElements
    setShowAllElements(next)
    setShowBusbars(next)
    setShowBusbarParts(next)
    setShowMountG34(next)
    setShowMountG56(next)
    setShowGroups(Object.fromEntries(
      [1, 2, 3, 4, 5, 6, 7, 8].map((n) => [n, next]),
    ))
    setShowQcBlocks(Object.fromEntries(
      Array.from({ length: 8 }, (_, i) => i + 1)
        .flatMap((n) => [`组${n}上`, `组${n}下`].map((name) => [name, next])),
    ))
    setShowDriverBlocks(Object.fromEntries(
      ['G_A', 'G_B', 'G_C', 'G_D'].flatMap((g) => ['上', '下'].map((side) => [`${g}${side}驱动块`, next])),
    ))
    setShowPacks(Object.fromEntries(PACKS.map((pack) => [pack, next])) as Partial<Record<PackName, boolean>>)
  }

  const onExport = async () => {
    try {
      const lastDir = localStorage.getItem('altium.layout.exportDir')
        || 'E:/AI_model/800_6_VPDB/gui/altium_tools'
      const d = await api.post<{ path: string; canceled: boolean }>('/api/dialog/folder', {
        title: '选择布局 JSON 导出文件夹',
        dir: lastDir,
      })
      if (d.canceled || !d.path) return
      localStorage.setItem('altium.layout.exportDir', d.path)
      const r = await api.post<{ path: string }>('/api/layout/export', { dir: d.path })
      setStatus(`布局 JSON 已导出：${r.path}`)
      toast.success(`已导出：${r.path}`)
    } catch (e) {
      const msg = errText(e)
      setStatusError(msg)
      toast.danger(msg)
    }
  }

  const onImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    try {
      const text = await file.text()
      const r = await api.post<LayoutData>('/api/layout/import', {
        text,
        filename: file.name,
      })
      setData(r)
      setImportedName(file.name)
      setDiffData(null)
      fittedRef.current = false
      setSyncLog((l) => [
        ...l,
        `已导入布局文件：${file.name}（器件 ${r.component_count ?? 0}，TopOverlay ${r.overlay_count ?? 0} 段，安装孔 ${r.mount_count ?? 0} 个）`,
      ])
      setStatus(`已导入布局：${file.name}（可点击「比对当前 PCB」查看差异并同步修改 PCB）`)
      toast.success(`已导入布局：${file.name}`)
    } catch (err) {
      const msg = errText(err)
      setStatusError(msg)
      toast.danger(msg)
    }
  }

  const onDiffPcb = async () => {
    setSyncBusy('diff')
    setStatus('正在读取当前 Altium PCB 并与导入布局比对差异 …')
    try {
      const r = await api.post<LayoutDiffData>('/api/layout/diff-pcb')
      setDiffData(r)
      setShowDiff(true)
      setSyncLog((l) => [...l, ...(r.lines || [])])
      const s = r.summary
      const ovDel = s.overlay_del_tracks + s.overlay_del_arcs
      const ovAdd = s.overlay_add_tracks + s.overlay_add_arcs
      const msg = `比对完成：器件移动 ${s.comp_move}，TopOverlay 删 ${ovDel} / 增 ${ovAdd}，安装孔移动 ${s.mount_move}`
      setStatus(msg)
      if (r.warnings?.length) toast.warning(msg)
      else toast.success(msg)
    } catch (err) {
      const msg = errText(err)
      setSyncLog((l) => [...l, `❌ 比对失败：${msg}`])
      setStatusError(msg)
      toast.danger(`比对失败：${msg}`)
    } finally {
      setSyncBusy('')
    }
  }

  const onApplyPcb = async () => {
    if (!diffData) return
    const s = diffData.summary
    const parts: string[] = []
    if (applyComponents && s.comp_move > 0) parts.push(`移动器件 ${s.comp_move} 个`)
    if (applyOverlay && (s.overlay_del_tracks + s.overlay_del_arcs + s.overlay_add_tracks + s.overlay_add_arcs) > 0) {
      parts.push(
        `TopOverlay 删除 ${s.overlay_del_tracks} Track + ${s.overlay_del_arcs} Arc，` +
        `新增 ${s.overlay_add_tracks} Track + ${s.overlay_add_arcs} Arc`,
      )
    }
    if (applyMounts && s.mount_move > 0) parts.push(`移动自由安装孔 ${s.mount_move} 个`)
    if (!parts.length) {
      toast.warning('当前勾选项没有需要修改的差异')
      return
    }
    const warnText = diffData.warnings?.length
      ? `\n\n⚠ 警告：\n${diffData.warnings.join('\n')}`
      : ''
    const ok = await confirm({
      title: '按导入布局修改实际 PCB',
      description:
        `将对当前 PCB（${diffData.board_name}）执行以下修改：\n• ${parts.join('\n• ')}` +
        `${warnText}\n\n此操作会直接修改 Altium 当前 PCB，是否继续？`,
      confirmText: '确认修改 PCB',
    })
    if (!ok) return

    setSyncBusy('apply')
    setStatus('正在按导入布局修改 Altium PCB …')
    try {
      const r = await api.post<LayoutApplyRes>('/api/layout/apply-pcb', {
        apply_components: applyComponents,
        apply_overlay: applyOverlay,
        apply_mounts: applyMounts,
      })
      setDiffData(r.diff)
      setSyncLog((l) => [...l, ...(r.lines || [])])
      const st = r.stats
      const failed = st.comp_failed + st.overlay_delete_failed + st.overlay_add_failed + st.mounts_failed
      const msg =
        `PCB 修改完成：器件 ${st.comp_moved}，` +
        `TopOverlay 删 ${st.overlay_deleted_tracks + st.overlay_deleted_arcs} / 增 ${st.overlay_added_tracks + st.overlay_added_arcs}，` +
        `安装孔 ${st.mounts_moved}` +
        (failed ? `（失败 ${failed}）` : '')
      setStatus(msg)
      if (failed) toast.warning(msg)
      else toast.success(msg)
    } catch (err) {
      const msg = errText(err)
      setSyncLog((l) => [...l, `❌ 修改 PCB 失败：${msg}`])
      setStatusError(msg)
      toast.danger(`修改 PCB 失败：${msg}`)
    } finally {
      setSyncBusy('')
    }
  }

  const onScan = async () => {
    setBusy(true)
    setStatus('正在扫描板框与器件位置 …')
    try {
      const r = await api.post<LayoutData>('/api/layout/scan')
      setData(r)
      setImportedName('')
      setDiffData(null)
      fittedRef.current = false
      setStatus(`扫描完成：${r.component_count ?? 0} 个器件`)
      toast.success(`扫描完成：${r.component_count ?? 0} 个器件`)
    } catch (e) {
      const msg = errText(e)
      setStatusError(msg)
      toast.danger(msg)
    } finally {
      setBusy(false)
    }
  }


    const diffSummary = diffData?.summary
    const totalPendingApply = diffSummary
      ? (applyComponents ? diffSummary.comp_move : 0)
        + (applyOverlay
          ? diffSummary.overlay_del_tracks + diffSummary.overlay_del_arcs
            + diffSummary.overlay_add_tracks + diffSummary.overlay_add_arcs
          : 0)
        + (applyMounts ? diffSummary.mount_move : 0)
      : 0

    return (
      <Page size="full">
        <PageHeader
          title="布局视图"
          description="扫描当前 PCB 查看布局，或导入布局 JSON / HTML 文件与当前 PCB 比对差异并同步修改实际 PCB 布局"
        />
        <div className="pg-col">
        <Card>
          <CardHeader
          title={importedName ? `${data?.board_name || 'PCB'}（已导入：${importedName}）` : (data?.board_name || 'PCB')}
          description={`${data?.scanned ? `${data?.component_count ?? 0} 个器件` : '未扫描器件'} · TopOverlay ${data?.overlay_count ?? 0} 段 · 安装孔 ${data?.mount_count ?? 0} 个 · ${data?.width?.toFixed(1) ?? '—'} × ${data?.height?.toFixed(1) ?? '—'} mm`}
          actions={
            <div className="btn-row">
              <Segmented
                size="sm"
                value={layer}
                options={[
                  { value: 'all', label: '全部层' },
                  { value: 'TOP', label: '顶层' },
                  { value: 'BOTTOM', label: '底层' },
                ]}
                onChange={(v) => setLayer(v as 'all' | 'TOP' | 'BOTTOM')}
              />
              <Button size="sm" variant="soft" onClick={onImport} disabled={busy || !!syncBusy}>
                导入板框
              </Button>
              <Button size="sm" variant="soft" onClick={() => fileRef.current?.click()} disabled={busy || !!syncBusy}>
                导入 JSON/HTML
              </Button>
              <Button size="sm" variant="soft" onClick={onExport} disabled={busy || !!syncBusy}>
                导出 JSON
              </Button>
              <Button
                size="sm"
                variant="soft"
                onClick={onDiffPcb}
                loading={syncBusy === 'diff'}
                disabled={busy || !!syncBusy || !data?.scanned}
              >
                比对当前 PCB
              </Button>
              <Button size="sm" variant="accent" onClick={onScan} loading={busy} disabled={!!syncBusy}>
                扫描器件
              </Button>
            </div>
          }
        />
        <CardBody>
          <input ref={fileRef} type="file" accept=".json,.html,.htm,application/json,text/html"
            style={{ display: 'none' }} onChange={onImportFile} />
          <div style={{
            display: 'grid',
            gap: 10,
            marginBottom: 12,
            minWidth: 0,
          }}>
            <div className="filter-group">
              <div className="filter-group__title">打包显示</div>
              <div style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
                gap: 6,
              }}>
                {PACKS.map((pack) => (
                  <Button key={pack} size="sm"
                    variant={showPacks[pack] === false ? 'outline' : 'accent'}
                    onClick={() => setShowPacks((v) => ({ ...v, [pack]: v[pack] === false }))}>
                    {pack}
                  </Button>
                ))}
              </div>
            </div>

            <div className="filter-group">
              <div className="filter-group__title">QC 块</div>
              <div style={{ display: 'grid', gap: 6, minWidth: 0 }}>
                {['上', '下'].map((side) => (
                  <div key={side} style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(8, minmax(0, 1fr))',
                    gap: 6,
                  }}>
                    {Array.from({ length: 8 }, (_, i) => i + 1).map((n) => {
                      const name = `组${n}${side}`
                      const visible = showQcBlocks[name] !== false
                      return (
                        <Button key={name} size="sm"
                          variant={visible ? 'accent' : 'outline'}
                          onClick={() => setShowQcBlocks((v) => ({ ...v, [name]: v[name] === false }))}>
                          {name}QC
                        </Button>
                      )
                    })}
                  </div>
                ))}
              </div>
            </div>

            <div className="filter-group">
              <div className="filter-group__title">驱动块</div>
              <div style={{ display: 'grid', gap: 6 }}>
                {['上', '下'].map((side) => (
                  <div key={side} style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
                    gap: 6,
                  }}>
                    {['G_A', 'G_B', 'G_C', 'G_D'].map((g) => {
                      const name = `${g}${side}驱动块`
                      const label = `${g}${side}`
                      const visible = showDriverBlocks[name] !== false
                      return (
                        <Button key={name} size="sm"
                          variant={visible ? 'accent' : 'outline'}
                          onClick={() => setShowDriverBlocks((v) => ({ ...v, [name]: v[name] === false }))}>
                          {label}
                        </Button>
                      )
                    })}
                  </div>
                ))}
              </div>
            </div>

            <div className="filter-group">
              <div className="filter-group__title">组外形</div>
              <div className="btn-row" style={{ marginBottom: 6 }}>
                <Button size="sm" variant={onlyGroups ? 'accent' : 'outline'}
                  onClick={() => setOnlyGroups((v) => !v)}>
                  {onlyGroups ? '只看组外形（已开）' : '只看组外形'}
                </Button>
              </div>
              <div style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(8, minmax(0, 1fr))',
                gap: 6,
              }}>
                {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                  <Button key={n} size="sm"
                    variant={showGroups[n] === false ? 'outline' : 'accent'}
                    onClick={() => setShowGroups((v) => ({ ...v, [n]: v[n] === false }))}>
                    组{n}外形
                  </Button>
                ))}
              </div>
            </div>

            <div className="filter-group btn-row">
              <Button size="sm" variant={showAllElements ? 'accent' : 'outline'}
                onClick={toggleAllElements}>
                全部元素
              </Button>
              <Button size="sm" variant={labels ? 'accent' : 'outline'} onClick={() => setLabels((v) => !v)}>
                位号
              </Button>
              <Button size="sm" variant={showBusbars ? 'accent' : 'outline'}
                onClick={() => setShowBusbars((v) => !v)}>
                汇流条框
              </Button>
              <Button size="sm" variant={showBusbarParts ? 'accent' : 'outline'}
                onClick={() => setShowBusbarParts((v) => !v)}>
                汇流条器件
              </Button>
              <Button size="sm" variant={showMountG34 ? 'accent' : 'outline'}
                onClick={() => setShowMountG34((v) => !v)}>
                组3/4安装孔
              </Button>
              <Button size="sm" variant={showMountG56 ? 'accent' : 'outline'}
                onClick={() => setShowMountG56((v) => !v)}>
                组5/6安装孔
              </Button>
              {diffData && (
                <Button size="sm" variant={showDiff ? 'accent' : 'outline'}
                  onClick={() => setShowDiff((v) => !v)}>
                  高亮差异
                </Button>
              )}
              <Button size="sm" variant="ghost"
                onClick={() => {
                  fittedRef.current = false
                  draw()
                }}>
                适应窗口
              </Button>
            </div>
          </div>
          <canvas
            ref={canvasRef}
            style={{ width: '100%', height: 'clamp(320px, 60vh, 780px)', display: 'block', touchAction: 'none' }}
            onMouseDown={onDown}
            onMouseMove={onMove}
            onMouseUp={onUp}
            onMouseLeave={onUp}
          />
          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', marginTop: 10, fontSize: 12 }}>
            <span><i style={{ background: LAYER_COLORS.TopLayer, display: 'inline-block', width: 10, height: 10, borderRadius: 2, marginRight: 5 }} />顶层器件</span>
            <span><i style={{ background: LAYER_COLORS.BottomLayer, display: 'inline-block', width: 10, height: 10, borderRadius: 2, marginRight: 5 }} />底层器件</span>
            <span><i style={{ background: LAYER_COLORS.MultiLayer, display: 'inline-block', width: 10, height: 10, borderRadius: 2, marginRight: 5 }} />多层器件</span>
            <span><i style={{ background: '#D97706', display: 'inline-block', width: 14, height: 2, marginRight: 5 }} />TopOverlay</span>
            <span><i style={{ background: '#64748B', display: 'inline-block', width: 10, height: 10, borderRadius: '50%', marginRight: 5 }} />安装孔</span>
            <span><i style={{ background: '#7C3AED', display: 'inline-block', width: 10, height: 10, borderRadius: 2, marginRight: 5 }} />汇流条器件（Copper2–11）</span>
            {diffData && showDiff && (
              <>
                <span><i style={{ borderTop: '2px dashed #EF4444', display: 'inline-block', width: 14, verticalAlign: 'middle', marginRight: 5 }} />将删除 TopOverlay</span>
                <span><i style={{ background: '#16A34A', display: 'inline-block', width: 14, height: 2, verticalAlign: 'middle', marginRight: 5 }} />将新增 TopOverlay</span>
                <span><i style={{ background: '#DB2777', display: 'inline-block', width: 10, height: 10, borderRadius: '50%', marginRight: 5 }} />位移箭头</span>
              </>
            )}

            <Text variant="caption" tone="subtle">滚轮缩放 · 拖动平移</Text>
          </div>
        </CardBody>
      </Card>

      {(importedName || diffData || syncLog.length > 0) && (
        <Card>
          <CardHeader
            title="导入布局 → 修改实际 PCB"
            description={
              importedName
                ? `当前已导入：${importedName} · 先点「比对当前 PCB」核对差异，确认后再点「应用布局到 PCB」`
                : '将当前视图中的布局与 Altium 实际 PCB 比对并同步修改'
            }
            actions={
              <div className="btn-row">
                <Button
                  size="sm"
                  variant="soft"
                  onClick={onDiffPcb}
                  loading={syncBusy === 'diff'}
                  disabled={busy || !!syncBusy || !data?.scanned}
                >
                  比对当前 PCB
                </Button>
                <Button
                  size="sm"
                  variant="accent"
                  onClick={onApplyPcb}
                  loading={syncBusy === 'apply'}
                  disabled={busy || !!syncBusy || !diffData || totalPendingApply === 0}
                >
                  应用布局到 PCB{totalPendingApply > 0 ? `（${totalPendingApply} 项）` : ''}
                </Button>
              </div>
            }
          />
          <CardBody>
            {diffData && (
              <>
                {diffData.warnings?.length > 0 && (
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                    {diffData.warnings.map((w, i) => (
                      <Badge key={i} tone="warning" variant="soft">⚠ {w}</Badge>
                    ))}
                  </div>
                )}

                <Grid minItemWidth={150} gap={3}>
                  <Stat
                    variant="card"
                    label="待移动器件"
                    value={String(diffData.summary.comp_move)}
                  />
                  <Stat
                    variant="card"
                    label="TopOverlay 删除"
                    value={`${diffData.summary.overlay_del_tracks}T + ${diffData.summary.overlay_del_arcs}A`}
                  />
                  <Stat
                    variant="card"
                    label="TopOverlay 新增"
                    value={`${diffData.summary.overlay_add_tracks}T + ${diffData.summary.overlay_add_arcs}A`}
                  />
                  <Stat
                    variant="card"
                    label="待移动安装孔"
                    value={String(diffData.summary.mount_move)}
                  />
                </Grid>

                <div className="stack-gap" />
                <Grid minItemWidth={180} gap={3}>
                  <Field label="同步器件位置" hint={`待移动 ${diffData.summary.comp_move} 个`}>
                    <Switch
                      checked={applyComponents}
                      disabled={!!syncBusy}
                      onChange={setApplyComponents}
                    />
                  </Field>
                  <Field
                    label="同步 TopOverlay 丝印"
                    hint={`删 ${diffData.summary.overlay_del_tracks + diffData.summary.overlay_del_arcs} / 增 ${diffData.summary.overlay_add_tracks + diffData.summary.overlay_add_arcs} 段`}
                  >
                    <Switch
                      checked={applyOverlay}
                      disabled={!!syncBusy}
                      onChange={setApplyOverlay}
                    />
                  </Field>
                  <Field label="同步自由安装孔" hint={`待移动 ${diffData.summary.mount_move} 个`}>
                    <Switch
                      checked={applyMounts}
                      disabled={!!syncBusy}
                      onChange={setApplyMounts}
                    />
                  </Field>
                </Grid>

                {diffData.comp_moves.length > 0 && (
                  <>
                    <div className="stack-gap" />
                    <Table
                      label="待移动器件明细"
                      data={diffData.comp_moves.map((m) => ({
                        key: m.designator,
                        designator: m.designator,
                        block: m.block || '—',
                        old_pos: `(${m.old_x.toFixed(2)}, ${m.old_y.toFixed(2)})`,
                        new_pos: `(${m.new_x.toFixed(2)}, ${m.new_y.toFixed(2)})`,
                        delta: `(${m.dx >= 0 ? '+' : ''}${m.dx.toFixed(2)}, ${m.dy >= 0 ? '+' : ''}${m.dy.toFixed(2)})`,
                      }))}
                      rowKey={(r) => r.key}
                      maxHeight={220}
                      scroll
                      columns={[
                        { key: 'designator', header: '位号', width: 150 },
                        { key: 'block', header: '所属块', width: 110 },
                        { key: 'old_pos', header: '原坐标 (mm)' },
                        { key: 'new_pos', header: '新坐标 (mm)' },
                        { key: 'delta', header: '偏移 Δ (mm)' },
                      ]}
                    />
                  </>
                )}
              </>
            )}

            {syncLog.length > 0 && (
              <>
                <div className="stack-gap" />
                <LogPanel lines={syncLog} onClear={() => setSyncLog([])} />
              </>
            )}
          </CardBody>
        </Card>
      )}
      </div>
    </Page>
  )
}

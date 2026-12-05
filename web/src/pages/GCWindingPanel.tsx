import { useState } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Progress,
  Switch,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'

type LayerCount = { layer: string; layer_label: string; count: number }
type SourceScan = {
  token: string
  range_mm: number[]
  layers: LayerCount[]
  elements?: { type: string; net: string }[]
  lines?: string[]
}
type TargetScan = {
  token: string
  range_mm: number[]
  layers: LayerCount[]
  lines?: string[]
}

const COPY_TYPES = [
  { id: 'polygon', label: '铺铜' },
  { id: 'fill', label: 'Fill' },
  { id: 'cutout', label: 'Cutout' },
  { id: 'region', label: 'Region' },
  { id: 'via', label: '过孔' },
]

export default function GCWindingPanel({
  setStatus,
  setStatusError,
}: Pick<PageProps, 'setStatus' | 'setStatusError'>) {
  const [source, setSource] = useState<SourceScan | null>(null)
  const [target, setTarget] = useState<TargetScan | null>(null)
  const [targetLayers, setTargetLayers] = useState<string[]>([])
  const [viaNets, setViaNets] = useState<string[]>([])
  const [shift, setShift] = useState<number | null>(null)
  const [copyTypes, setCopyTypes] = useState<Record<string, boolean>>({
    polygon: true, fill: true, cutout: true, region: true, via: true,
  })
  const [busy, setBusy] = useState<'' | 'scan' | 'target' | 'shift' | 'operate' | 'delete'>('')
  const [progress, setProgress] = useState<{
    percent: number; stage: string; done: number; total: number
  } | null>(null)
  const [log, setLog] = useState<string[]>([])

  const readSource = async () => {
    setBusy('scan')
    setStatus('正在读取四边界并扫描源元素 …')
    try {
      const r = await api.post<SourceScan>('/api/winding/gc_scan')
      setSource(r)
      setViaNets(Array.from(new Set(
        (r.elements || [])
          .filter((e) => e.type === 'via' && e.net)
          .map((e) => e.net),
      )))
      setShift(null)
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`源扫描完成：${r.layers?.length ?? 0} 层`)
      toast.success('源扫描完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 源扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`源扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const readTarget = async () => {
    setBusy('target')
    setStatus('正在读取目标边界元素 …')
    try {
      const r = await api.post<TargetScan>('/api/winding/gc_target_scan')
      setTarget(r)
      setTargetLayers([])
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`目标扫描完成：${r.layers?.length ?? 0} 层`)
      toast.success('目标扫描完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 目标扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`目标扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const readShift = async () => {
    setBusy('shift')
    setStatus('正在读取两颗电阻的 X 坐标差 …')
    try {
      const r = await api.post<{ shift_mil: number; shift_mm: number }>(
        '/api/winding/read_shift_x',
      )
      setShift(r.shift_mil)
      setLog((l) => [...l, `X 位移 = ${r.shift_mil} mil（${r.shift_mm} mm）`])
      setStatus(`X 位移 = ${r.shift_mm} mm`)
      toast.success(`X 位移 = ${r.shift_mm} mm`)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 读取 X 位移失败：${msg}`])
      setStatusError(msg)
      toast.danger(msg)
    } finally {
      setBusy('')
    }
  }

  const operate = async () => {
    if (!source) return
    const types = COPY_TYPES.filter((t) => copyTypes[t.id]).map((t) => t.id)
    if (!types.length) {
      toast.danger('请至少选择一种复制内容')
      return
    }
    const ok = await confirm({
      title: '执行 G-C/D X 向复制',
      description:
        `将按 X 位移 ${shift ?? '未读取'} mil 复制：` +
        `${COPY_TYPES.filter((t) => copyTypes[t.id]).map((t) => t.label).join('、')}。` +
        '\n会按目标位置映射网络，并直接修改 PCB，是否继续？',
      confirmText: '执行',
    })
    if (!ok) return
    setBusy('operate')
    setProgress({ percent: 0, stage: '准备复制', done: 0, total: 0 })
    setStatus('正在执行 X 向复制 …')
    let polling = true
    const poll = async () => {
      if (!polling) return
      try {
        const p = await api.get<{
          percent: number; stage: string; done: number; total: number
        }>('/api/winding/gc_progress')
        setProgress({
          percent: p.percent ?? 0, stage: p.stage || '处理中',
          done: p.done ?? 0, total: p.total ?? 0,
        })
      } catch {
        // progress is advisory; the operation's own response is authoritative
      }
    }
    const timer = window.setInterval(poll, 600)
    void poll()
    try {
      const r = await api.post<{
        lines: string[]
        created_polygons: number
        created_fills: number
        created_cutouts: number
        created_regions: number
        created_vias: number
        net_pairs: number
      }>('/api/winding/gc_operate', {
        token: source.token,
        include_types: types,
        via_nets: viaNets,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `复制完成：铺铜 ${r.created_polygons}，fill ${r.created_fills}，` +
        `cutout ${r.created_cutouts}，Region ${r.created_regions}，` +
        `过孔 ${r.created_vias}，网络映射 ${r.net_pairs}`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ X 向复制失败：${msg}`])
      setStatusError(msg)
      toast.danger(`复制失败：${msg}`)
    } finally {
      polling = false
      window.clearInterval(timer)
      setProgress((p) => (p ? { ...p, percent: 100, stage: '完成' } : null))
      window.setTimeout(() => setProgress(null), 900)
      setBusy('')
    }
  }

  const deleteTarget = async (layersArg?: string[]) => {
    const layers = layersArg ?? targetLayers
    if (!target || layers.length === 0) return
    const labels = target.layers
      .filter((m) => layers.includes(m.layer))
      .map((m) => m.layer_label)
      .join(' / ')
    const ok = await confirm({
      title: '删除目标边界内元素',
      description:
        `将删除目标范围内 ${labels} 上的铺铜/fill/cutout/Region/过孔。\n` +
        '此操作会直接修改 PCB，是否继续？',
      confirmText: '删除',
    })
    if (!ok) return
    setBusy('delete')
    setStatus(`正在删除目标层 ${labels} …`)
    try {
      const r = await api.post<{ lines: string[] }>('/api/winding/gc_target_delete', {
        token: target.token,
        layers,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      setTarget(null)
      setTargetLayers([])
      setStatus('目标元素删除完成')
      toast.success('目标元素删除完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 目标删除失败：${msg}`])
      setStatusError(msg)
      toast.danger(`删除失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const viaRows = (() => {
    const counts = new Map<string, number>()
    for (const e of source?.elements || []) {
      if (e.type !== 'via' || !e.net) continue
      counts.set(e.net, (counts.get(e.net) || 0) + 1)
    }
    return Array.from(counts, ([net, count]) => ({ net, count }))
      .sort((a, b) => b.count - a.count || a.net.localeCompare(b.net))
  })()

  const layerTable = (rows: LayerCount[]) => (
    <Table
      label="按层统计"
      columns={[
        { key: 'layer', header: '层' },
        { key: 'count', header: '元素数量' },
      ]}
      data={rows.map((r) => ({
        layer: r.layer_label,
        count: String(r.count),
        key: r.layer,
      }))}
      rowKey={(r) => r.key}
      maxHeight={240}
      scroll
    />
  )

  return (
    <>
      <Card>
        <CardHeader
          title="源边界（四边界扫描）"
          description="选中 4 条 TopOverlay 边界线；X 范围取两条竖线，Y 范围取两条横线。"
          actions={
            <Button size="sm" variant="soft" onClick={readSource}
              loading={busy === 'scan'} disabled={!!busy}>
              读取源边界
            </Button>
          }
        />
        <CardBody>
          {source ? (
            <>
              <Text variant="caption" tone="subtle">
                源范围 X mm：{source.range_mm?.[0]} ~ {source.range_mm?.[2]}；
                Y mm：{source.range_mm?.[1]} ~ {source.range_mm?.[3]}
              </Text>
              <div className="stack-gap" />
              {layerTable(source.layers || [])}
              {viaRows.length > 0 ? (
                <>
                  <div className="stack-gap" />
                  <span className="section-label">
                    过孔网络（勾选要复制的网络，共 {viaRows.length} 种）
                  </span>
                  <div className="switch-list">
                    {viaRows.map((row) => (
                      <div key={row.net} className="switch-row">
                        <Switch
                          checked={viaNets.includes(row.net)}
                          onChange={(v) => setViaNets((cur) =>
                            v ? [...cur, row.net] : cur.filter((x) => x !== row.net))}
                        />
                        <Text variant="caption" className="mono">{row.net}</Text>
                        <Text variant="caption" tone="subtle">{row.count} 个</Text>
                      </div>
                    ))}
                  </div>
                  <div className="btn-row" style={{ marginTop: 8 }}>
                    <Button size="sm" variant="soft"
                      onClick={() => setViaNets(viaRows.map((r) => r.net))}>
                      全选过孔网络
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setViaNets([])}>
                      清空过孔网络
                    </Button>
                  </div>
                </>
              ) : null}
              <div className="stack-gap" />
              <span className="section-label">复制内容（可独立开关）</span>
              <div className="btn-row">
                {COPY_TYPES.map((t) => (
                  <Button key={t.id} size="sm"
                    variant={copyTypes[t.id] ? 'accent' : 'outline'}
                    onClick={() => setCopyTypes((cur) => ({
                      ...cur, [t.id]: !cur[t.id],
                    }))}>
                    {t.label}
                  </Button>
                ))}
              </div>
              <div className="stack-gap" />
              <div className="btn-row">
                <Badge tone={shift !== null ? 'success' : 'warning'} variant="soft">
                  X 位移：{shift !== null ? `${shift} mil` : '未读取'}
                </Badge>
              </div>
              <div className="action-bar">
                <Button size="sm" variant="soft" onClick={readShift}
                  loading={busy === 'shift'} disabled={!!busy}>
                  读取 X 位移量
                </Button>
                <Button size="sm" variant="accent" onClick={operate}
                  loading={busy === 'operate'}
                  disabled={!!busy || shift === null || !Object.values(copyTypes).some(Boolean)}>
                  执行复制
                </Button>
              </div>
              {progress ? (
                <div style={{ marginTop: 12 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
                    <Text variant="caption" tone="subtle">
                      {progress.stage}
                      {progress.total > 0 ? `：${progress.done}/${progress.total}` : ''}
                    </Text>
                    <Text variant="caption" tone="subtle">{progress.percent}%</Text>
                  </div>
                  <Progress value={progress.percent} label={progress.stage} />
                </div>
              ) : null}
            </>
          ) : (
            <Text variant="caption" tone="subtle">
              选中源区域四条 TopOverlay 边界线后点右上角「读取源边界」。
            </Text>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader
          title="目标边界（读取 / 按层删除）"
          description="选中目标区域四条 TopOverlay 边界线，读取后按层勾选删除。"
          actions={
            <Button size="sm" variant="soft" onClick={readTarget}
              loading={busy === 'target'} disabled={!!busy}>
              读取目标边界
            </Button>
          }
        />
        <CardBody>
          {target ? (
            <>
              <Text variant="caption" tone="subtle">
                目标范围 X mm：{target.range_mm?.[0]} ~ {target.range_mm?.[2]}；
                Y mm：{target.range_mm?.[1]} ~ {target.range_mm?.[3]}
              </Text>
              <div className="stack-gap" />
              <div className="switch-list">
                {(target.layers || []).map((m) => (
                  <div key={m.layer} className="switch-row">
                    <Switch checked={targetLayers.includes(m.layer)}
                      onChange={(v) => setTargetLayers((cur) =>
                        v ? [...cur, m.layer] : cur.filter((x) => x !== m.layer))} />
                    <Text variant="caption">{m.layer_label}</Text>
                    <Text variant="caption" tone="subtle">{m.count} 个元素</Text>
                  </div>
                ))}
              </div>
              <div className="action-bar">
                <Button size="sm" variant="soft"
                  disabled={!!busy || !target.layers?.length}
                  onClick={() => {
                    const all = (target.layers || []).map((m) => m.layer)
                    const full = all.length > 0
                      && all.every((l) => targetLayers.includes(l))
                    setTargetLayers(full ? [] : all)
                  }}>
                  {target.layers?.length
                    && target.layers.every((m) => targetLayers.includes(m.layer))
                    ? '取消全选' : '全选'}
                </Button>
                <Button size="sm" variant="danger" onClick={() => deleteTarget()}
                  loading={busy === 'delete'}
                  disabled={!!busy || targetLayers.length === 0}>
                  删除选中层
                </Button>
                <Button size="sm" variant="danger"
                  loading={busy === 'delete'}
                  disabled={!!busy || !target.layers?.length}
                  onClick={() => deleteTarget((target.layers || []).map((m) => m.layer))}>
                  全选删除
                </Button>
              </div>
            </>
          ) : (
            <Text variant="caption" tone="subtle">
              选中目标区域四条 TopOverlay 边界线后点右上角「读取目标边界」。
            </Text>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="操作记录" description="G-C/D 扫描、复制与删除反馈" />
        <CardBody>
          <LogPanel lines={log} onClear={() => setLog([])} />
        </CardBody>
      </Card>
    </>
  )
}

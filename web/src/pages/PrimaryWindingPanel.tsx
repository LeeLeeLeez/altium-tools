import { useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Switch,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'

type LayerRow = {
  layer: string
  layer_label: string
  dest: string
  dest_label: string
  polygon: number
  cutout: number
  arc: number
  fill: number
  count: number
}

type Element = {
  type: 'polygon' | 'cutout' | 'arc' | 'fill'
  name: string
  layer: string
  layer_label: string
  dest_label: string
  net: string
  bbox_mm: number[]
}

type Scan = {
  token: string
  range_mm: number[]
  layers: LayerRow[]
  mapping: { source: string; source_label: string; dest: string; dest_label: string }[]
  elements: Element[]
  copy_count: number
  lines?: string[]
}

type Apply = {
  created_polygons: number
  created_cutouts: number
  created_arcs: number
  created_fills: number
  pourover_set: number
  failed: number
  lines: string[]
}

type TargetRow = {
  layer: string
  layer_label: string
  polygon: number
  cutout: number
  arc: number
  fill: number
  count: number
}

type TargetElement = {
  type: string
  label: string
  layer: string
  layer_label: string
  name: string
  net: string
  bbox_mm: number[]
}

type TargetScan = {
  token: string
  total: number
  range_mm: number[]
  layers: TargetRow[]
  elements: TargetElement[]
  lines?: string[]
}

type TargetDelete = {
  deleted: number
  failed: number
  layers: string[]
  lines: string[]
}

const KIND_CN: Record<string, string> = {
  polygon: '铺铜',
  cutout: 'Cutout',
  arc: 'Arc',
  fill: 'Fill',
}

export default function PrimaryWindingPanel({
  setStatus,
  setStatusError,
}: Pick<PageProps, 'setStatus' | 'setStatusError'>) {
  const [scan, setScan] = useState<Scan | null>(null)
  const [busy, setBusy] = useState<
    '' | 'scan' | 'apply' | 'target' | 'target-del'
  >('')
  const [target, setTarget] = useState<TargetScan | null>(null)
  const [targetLayers, setTargetLayers] = useState<string[]>([])
  const [log, setLog] = useState<string[]>([])

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在识别原边绕组范围内的元素 …')
    try {
      const r = await api.post<Scan>('/api/winding/primary/scan')
      setScan(r)
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `识别完成：${r.copy_count} 个元素（铺铜仅 SWA/SWB）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 识别失败：${msg}`])
      setStatusError(msg)
      toast.danger(`识别失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onApply = async () => {
    if (!scan) return
    const rows = scan.layers
      .filter((r) => r.count > 0)
      .map((r) => `${r.layer_label} → ${r.dest_label}`)
      .join('、')
    const ok = await confirm({
      title: '执行原边绕组复制',
      description:
        `将把 ${scan.copy_count} 个元素按 ${rows || '（无可复制层）'} 复制到对应层，` +
        '同坐标放置；目标层原有元素不动（相同位置自动跳过）。\n' +
        '此操作会直接修改 PCB，是否继续？',
      confirmText: '执行复制',
    })
    if (!ok) return
    setBusy('apply')
    setStatus('正在复制原边绕组元素 …')
    try {
      const r = await api.post<Apply>('/api/winding/primary/apply', {
        token: scan.token,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      const msg =
        `复制完成：铺铜 ${r.created_polygons}，cutout ${r.created_cutouts}，` +
        `arc ${r.created_arcs}，fill ${r.created_fills}` +
        (r.failed ? `，失败 ${r.failed}` : '')
      setStatus(msg)
      toast.success(msg)
      setScan(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 复制失败：${msg}`])
      setStatusError(msg)
      toast.danger(`复制失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onTargetScan = async () => {
    setBusy('target')
    setStatus('正在读取目标层元素 …')
    try {
      const r = await api.post<TargetScan>('/api/winding/primary/target_scan')
      setTarget(r)
      setTargetLayers([])
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `目标层读取完成：${r.total} 个元素`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 目标层读取失败：${msg}`])
      setStatusError(msg)
      toast.danger(`目标层读取失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onTargetDelete = async () => {
    if (!target || targetLayers.length === 0) return
    const labels = target.layers
      .filter((r) => targetLayers.includes(r.layer))
      .map((r) => r.layer_label)
      .join(' / ')
    const ok = await confirm({
      title: '删除目标层元素',
      description:
        `将删除 ${labels} 上的铺铜 / cutout / arc / fill（整层，不限边界）。\n` +
        '删除后可以重新执行复制。此操作会直接修改 PCB，是否继续？',
      confirmText: '删除',
    })
    if (!ok) return
    setBusy('target-del')
    setStatus(`正在删除 ${labels} …`)
    try {
      const r = await api.post<TargetDelete>(
        '/api/winding/primary/target_delete',
        { token: target.token, layers: targetLayers },
      )
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `已删除 ${r.deleted} 个元素`
      setStatus(msg)
      toast.success(msg)
      setTarget(null)
      setTargetLayers([])
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 目标层删除失败：${msg}`])
      setStatusError(msg)
      toast.danger(`目标层删除失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <>
      <Card>
        <CardHeader
          title="原边绕组复制"
          description="选 4 条 TopOverlay 边界线；识别范围内的铺铜（仅 SWA/SWB）、cutout、arc、fill，再复制到配对层"
          actions={
            <div className="btn-row">
              <Button
                size="sm"
                variant="soft"
                onClick={onScan}
                loading={busy === 'scan'}
                disabled={!!busy}
              >
                识别原边绕组
              </Button>
              <Button
                size="sm"
                variant="accent"
                onClick={onApply}
                loading={busy === 'apply'}
                disabled={!!busy || !scan}
              >
                执行复制
              </Button>
            </div>
          }
        />
        <CardBody>
          <Text variant="caption" tone="subtle" className="hint-text">
            1. 在 Altium 里选中 4 条 <b>TopOverlay 边界线</b>，围成要复制的区域；
            2. 点「识别原边绕组」；3. 核对每层元素；4. 点「执行复制」。
            铺铜只取网络 <b>SWA / SWB</b>（SGND 等不复制），复制后属性设为
            <b>Pour Over Same Net Polygons Only</b>；arc 只取<b>本层</b>（不含
            MultiLayer）、必须是 <b>360° 整圆</b>，同层完全重合的重复 arc 只算一条；
            cutout / fill 取边界内中心。
          </Text>

          <div className="stack-gap" />
          {scan ? (
            <>
              <Text variant="caption" tone="subtle">
                范围 mm：X {scan.range_mm?.[0]} ~ {scan.range_mm?.[2]}；Y{' '}
                {scan.range_mm?.[1]} ~ {scan.range_mm?.[3]}　|　共{' '}
                {scan.copy_count} 个元素
              </Text>

              <div className="stack-gap" />
              <span className="section-label">层映射</span>
              <Table
                label="层映射"
                columns={[
                  { key: 'src', header: '源层' },
                  { key: 'dst', header: '目标层' },
                ]}
                data={(scan.mapping || []).map((m) => ({
                  src: m.source_label,
                  dst: m.dest_label,
                  key: m.source,
                }))}
                rowKey={(r) => r.key}
                maxHeight={200}
                scroll
              />

              <div className="stack-gap" />
              <span className="section-label">每层元素</span>
              <Table
                label="每层元素"
                columns={[
                  { key: 'src', header: '源层' },
                  { key: 'dst', header: '目标层' },
                  { key: 'polygon', header: '铺铜' },
                  { key: 'cutout', header: 'Cutout' },
                  { key: 'arc', header: 'Arc' },
                  { key: 'fill', header: 'Fill' },
                  { key: 'count', header: '合计' },
                ]}
                data={(scan.layers || []).map((r) => ({
                  src: r.layer_label,
                  dst: r.dest_label,
                  polygon: String(r.polygon),
                  cutout: String(r.cutout),
                  arc: String(r.arc),
                  fill: String(r.fill),
                  count: String(r.count),
                  key: r.layer,
                }))}
                rowKey={(r) => r.key}
                maxHeight={240}
                scroll
              />

              <div className="stack-gap" />
              <span className="section-label">元素清单</span>
              <Table
                label="元素清单"
                columns={[
                  { key: 'type', header: '类型' },
                  { key: 'name', header: '名称' },
                  { key: 'layer', header: '源层' },
                  { key: 'dest', header: '目标层' },
                  { key: 'net', header: '网络' },
                  { key: 'bbox', header: '范围 mm' },
                ]}
                data={(scan.elements || []).map((e, i) => ({
                  type: KIND_CN[e.type] || e.type,
                  name: e.name,
                  layer: e.layer_label,
                  dest: e.dest_label,
                  net: e.net || '—',
                  bbox: e.bbox_mm.join(' ~ '),
                  key: `${i}`,
                }))}
                rowKey={(r) => r.key}
                maxHeight={360}
                scroll
              />
            </>
          ) : (
            <Text variant="caption" tone="subtle">
              还没有识别结果。选中 4 条 TopOverlay 边界线后点右上角「识别原边绕组」。
            </Text>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader
          title="目标层（L11-P ~ L14-P）"
          description="同样先选 4 条 TopOverlay 边界线：读取边界内的目标层元素，删除后重做"
          actions={
            <div className="btn-row">
              <Button
                size="sm"
                variant="soft"
                onClick={onTargetScan}
                loading={busy === 'target'}
                disabled={!!busy}
              >
                读取目标层
              </Button>
              <Button
                size="sm"
                variant="danger"
                onClick={onTargetDelete}
                loading={busy === 'target-del'}
                disabled={!!busy || !target || targetLayers.length === 0}
              >
                删除选中层
              </Button>
            </div>
          }
        />
        <CardBody>
          {target ? (
            <>
              <Text variant="caption" tone="subtle">
                范围 mm：X {target.range_mm?.[0]} ~ {target.range_mm?.[2]}；Y{' '}
                {target.range_mm?.[1]} ~ {target.range_mm?.[3]}　|　共{' '}
                {target.total} 个元素（边界内）
              </Text>
              <div className="stack-gap" />
              <div className="switch-list">
                {(target.layers || []).map((r) => (
                  <div key={r.layer} className="switch-row">
                    <Switch
                      checked={targetLayers.includes(r.layer)}
                      onChange={(v) =>
                        setTargetLayers((cur) =>
                          v ? [...cur, r.layer] : cur.filter((x) => x !== r.layer),
                        )
                      }
                    />
                    <Text variant="caption">{r.layer_label}</Text>
                    <Text variant="caption" tone="subtle">
                      铺铜 {r.polygon}｜cutout {r.cutout}｜arc {r.arc}｜fill{' '}
                      {r.fill}｜合计 {r.count}
                    </Text>
                  </div>
                ))}
              </div>
              <div className="btn-row" style={{ marginTop: 8 }}>
                <Button
                  size="sm"
                  variant="soft"
                  onClick={() =>
                    setTargetLayers((target.layers || []).map((r) => r.layer))
                  }
                >
                  全选
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setTargetLayers([])}
                >
                  清空
                </Button>
              </div>

              <div className="stack-gap" />
              <span className="section-label">目标层元素清单</span>
              <Table
                label="目标层元素"
                columns={[
                  { key: 'type', header: '类型' },
                  { key: 'layer', header: '层' },
                  { key: 'net', header: '网络' },
                  { key: 'name', header: '名称' },
                  { key: 'bbox', header: '位置 mm' },
                ]}
                data={(target.elements || []).map((e, i) => ({
                  type: e.label,
                  layer: e.layer_label,
                  net: e.net || '—',
                  name: e.name || '—',
                  bbox: e.bbox_mm.join(' ~ '),
                  key: `${i}`,
                }))}
                rowKey={(r) => r.key}
                maxHeight={320}
                scroll
              />
            </>
          ) : (
            <Text variant="caption" tone="subtle">
              还没有读取。先选中 4 条 TopOverlay 边界线，再点右上角「读取目标层」，
              查看 L11-P ~ L14-P 在边界内现有的元素。
            </Text>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="操作记录" description="识别与复制的逐条反馈" />
        <CardBody>
          <LogPanel lines={log} onClear={() => setLog([])} />
        </CardBody>
      </Card>
    </>
  )
}

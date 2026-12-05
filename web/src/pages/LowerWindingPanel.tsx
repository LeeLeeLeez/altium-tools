import { useState } from 'react'
import {
  Badge,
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
import type { PageProps, WindingDelete, WindingMirror, WindingScan } from '../types'

const BOUNDARY_TIP =
  '选中 4 个对象：最左 MOS、最右 MOS、上水平 TopOverlay 线、下水平 TopOverlay 线。'

function withTimeout<T>(p: Promise<T>, ms = 20000): Promise<T> {
  return Promise.race([
    p,
    new Promise<T>((_, reject) =>
      setTimeout(() => reject(new Error('请求超时，请重新选中后重试')), ms)),
  ])
}

export default function LowerWindingPanel({
  setStatus,
  setStatusError,
  variant = 'ga_d',
}: Pick<PageProps, 'setStatus' | 'setStatusError'> & {
  variant?: 'ga_d' | 'gb_c'
}) {
  const mirrorOnly = variant === 'ga_d'
  const viaRule = variant === 'gb_c'
    ? '铺铜按驱动块规则镜像/平移；过孔只复制勾选网络：Vout/NetJP7_/NetJP10_ 走镜像，其余走平移'
    : '铺铜、Fill、Cutout、Region 全部镜像；过孔只复制下方勾选网络的'
  const boundaryTip = variant === 'ga_d'
    ? '选中 4 条 TopOverlay 边界线，围成需要扫描的矩形区域，不需要选 MOS。'
    : BOUNDARY_TIP
  const panelTitle = variant === 'gb_c'
    ? 'G-B/C副边绕组下绕线柱'
    : 'G-A/D副边绕组下绕线柱'

  const [upper, setUpper] = useState<WindingScan | null>(null)
  const [lower, setLower] = useState<WindingScan | null>(null)
  const [busy, setBusy] = useState<'' | 'upper' | 'axis' | 'shift' | 'operate' | 'lower' | 'delete'>('')
  const [selected, setSelected] = useState<string[]>([])
  const [axis, setAxis] = useState<number | null>(null)
  const [shift, setShift] = useState<number | null>(null)
  const [viaNets, setViaNets] = useState<string[]>([])
  const [log, setLog] = useState<string[]>([])

  const readUpper = async () => {
    setBusy('upper')
    setStatus('正在读取上绕线柱元素 …')
    try {
      const r = await api.post<WindingScan>('/api/winding/scan', {
        include_vias: true,
        exclude_p_layers: variant === 'ga_d',
        boundary_only: variant === 'ga_d',
      })
      setUpper(r)
      setViaNets(Array.from(new Set(
        (r.elements || [])
          .filter((e) => e.type === 'via' && e.net)
          .map((e) => e.net),
      )))
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`上部读取完成：${r.layers?.length ?? 0} 层`)
      toast.success('上部元素读取完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 上部读取失败：${msg}`])
      setStatusError(msg)
      toast.danger(`上部读取失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onReadAxis = async () => {
    setBusy('axis')
    setStatus('正在读取镜像水平线 …')
    try {
      const r = await withTimeout(api.post<{ axis_value: number }>('/api/winding/read_axis'))
      setAxis(r.axis_value)
      setLog((l) => [...l, `镜像线 Y = ${r.axis_value}`])
      toast.success(`镜像线 Y = ${r.axis_value}`)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 读取镜像线失败：${msg}`])
      setStatusError(msg)
      toast.danger(msg)
    } finally {
      setBusy('')
    }
  }

  const onReadShift = async () => {
    setBusy('shift')
    setStatus('正在读取复制位移量 …')
    try {
      const r = await withTimeout(api.post<{ shift_mil: number; shift_mm: number }>('/api/winding/read_shift'))
      setShift(r.shift_mil)
      setLog((l) => [...l, `复制位移 = ${r.shift_mil} mil（${r.shift_mm} mm）`])
      toast.success(`位移 = ${r.shift_mm} mm`)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 读取位移失败：${msg}`])
      setStatusError(msg)
      toast.danger(msg)
    } finally {
      setBusy('')
    }
  }

  const onOperate = async () => {
    if (!upper) return
    const ok = await confirm({
      title: mirrorOnly ? '执行镜像复制' : '执行镜像 + 平移',
      description: mirrorOnly
        ? `镜像线 Y=${axis ?? '未读取'}。${viaRule}；不再执行位移复制。`
        : `镜像线 Y=${axis ?? '未读取'}，位移=${shift ?? '未读取'} mil。` +
          `${viaRule}；Top/Bot 铺铜平移。`,
      confirmText: '操作',
    })
    if (!ok) return
    setBusy('operate')
    setStatus(mirrorOnly ? '正在执行镜像复制 …' : '正在同时执行镜像与平移 …')
    try {
      const r = await withTimeout(api.post<{
        lines: string[]
        lower: WindingScan
      }>('/api/winding/operate', {
        token: upper.token,
        via_profile: variant,
        via_nets: viaNets,
      }), 600000)
      setLower(r.lower || null)
      setSelected([])
      setLog((l) => [...l, ...(r.lines || [])])
      const doneMsg = mirrorOnly ? '镜像复制完成' : '镜像 + 平移完成'
      setStatus(doneMsg)
      toast.success(doneMsg)
      setUpper(null)
      setAxis(null)
      setShift(null)
      setViaNets([])
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 操作失败：${msg}`])
      setStatusError(msg)
      toast.danger(`操作失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const readLower = async () => {
    setBusy('lower')
    setStatus('正在读取下绕线柱元素 …')
    try {
      const r = await api.post<WindingScan>('/api/winding/scan', {
        include_vias: true,
        exclude_p_layers: variant === 'ga_d',
        boundary_only: variant === 'ga_d',
      })
      setLower(r)
      setSelected([])
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`下部读取完成：${r.layers?.length ?? 0} 层`)
      toast.success('下部元素读取完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 下部读取失败：${msg}`])
      setStatusError(msg)
      toast.danger(`下部读取失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onDelete = async () => {
    if (!lower || selected.length === 0) return
    const labels = selected
      .map((l) => lower.layers.find((m) => m.layer === l)?.layer_label || l)
      .join(' / ')
    const ok = await confirm({
      title: '删除下绕线柱元素',
      description: `将删除 ${labels} 上的元素，并同步删除对应副本。是否继续？`,
      confirmText: '删除',
    })
    if (!ok) return
    setBusy('delete')
    try {
      const r = await api.post<WindingDelete>('/api/winding/delete', {
        layers: selected,
        token: lower.token,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      toast.success('删除完成')
      setLower(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 删除失败：${msg}`])
      setStatusError(msg)
      toast.danger(`删除失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const viaRows = (() => {
    const counts = new Map<string, number>()
    for (const e of upper?.elements || []) {
      if (e.type !== 'via' || !e.net) continue
      counts.set(e.net, (counts.get(e.net) || 0) + 1)
    }
    return Array.from(counts, ([net, count]) => ({ net, count }))
      .sort((a, b) => b.count - a.count || a.net.localeCompare(b.net))
  })()

  const layerTable = (info: WindingScan) => (
    <Table
      label="层元素"
      columns={[
        { key: 'layer', header: '层' },
        { key: 'count', header: '元素数' },
      ]}
      data={(info.layers || []).map((m) => ({
        layer: m.layer_label,
        count: m.count,
      }))}
      rowKey={(r) => r.layer}
      maxHeight={240}
      scroll
    />
  )

  return (
    <>
      <Card>
        <CardHeader
          title="上部源（读取）"
          description={boundaryTip}
          actions={
            <Button
              size="sm"
              variant="soft"
              onClick={readUpper}
              loading={busy === 'upper'}
              disabled={!!busy}
            >
              读取上部源
            </Button>
          }
        />
        <CardBody>
          {upper ? (
            <>
              <Text variant="caption" tone="subtle">
                范围 X mm：{upper.range_mm?.[0]} ~ {upper.range_mm?.[2]}；待镜像{' '}
                {upper.elements?.length ?? 0} 个元素
              </Text>
              <div className="stack-gap" />
              {layerTable(upper)}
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
              <div className="btn-row">
                <Badge tone={axis !== null ? 'success' : 'warning'} variant="soft">
                  镜像线 Y：{axis ?? '未读取'}
                </Badge>
                {variant === 'gb_c' ? (
                  <Badge tone={shift !== null ? 'success' : 'warning'} variant="soft">
                    复制位移：{shift !== null ? `${shift} mil` : '未读取'}
                  </Badge>
                ) : null}
                <Text variant="caption" tone="subtle">
                  过孔网络已选 {viaNets.length}/{viaRows.length}
                </Text>
              </div>
              <div className="action-bar">
                <Button
                  size="sm"
                  variant="soft"
                  onClick={onReadAxis}
                  loading={busy === 'axis'}
                  disabled={busy === 'axis' || busy === 'upper'}
                >
                  读取镜像水平线
                </Button>
                {variant === 'gb_c' ? (
                  <Button
                    size="sm"
                    variant="soft"
                    onClick={onReadShift}
                    loading={busy === 'shift'}
                    disabled={busy === 'shift' || busy === 'upper'}
                  >
                    读取复制位移量
                  </Button>
                ) : null}
                <Button
                  size="sm"
                  variant="accent"
                  onClick={onOperate}
                  loading={busy === 'operate'}
                  disabled={busy === 'operate' || busy === 'upper' || busy === 'axis'
                    || busy === 'shift' || !upper || axis === null
                    || (!mirrorOnly && shift === null)}
                >
                  {mirrorOnly ? '执行镜像复制' : '执行镜像 + 平移'}
                </Button>
              </div>
            </>
          ) : (
            <Text variant="caption" tone="subtle">
              先选中上部四边界，点右上角「读取上部源」。
            </Text>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader
          title={`${panelTitle}（读取 / 按层删除）`}
          description={boundaryTip}
          actions={
            <Button
              size="sm"
              variant="soft"
              onClick={readLower}
              loading={busy === 'lower'}
              disabled={!!busy}
            >
              读取下部边界
            </Button>
          }
        />
        <CardBody>
          {lower ? (
            <>
              <Text variant="caption" tone="subtle">
                范围 X mm：{lower.range_mm?.[0]} ~ {lower.range_mm?.[2]}；元素{' '}
                {lower.elements?.length ?? 0} 个
              </Text>
              <div className="stack-gap" />
              <div className="switch-list">
                {(lower.layers || []).map((m) => (
                  <div key={m.layer} className="switch-row">
                    <Switch
                      checked={selected.includes(m.layer)}
                      onChange={(v) =>
                        setSelected((cur) =>
                          v ? [...cur, m.layer] : cur.filter((x) => x !== m.layer),
                        )
                      }
                    />
                    <Text variant="caption">{m.layer_label}</Text>
                    <Text variant="caption" tone="subtle">
                      {m.count} 个元素
                    </Text>
                  </div>
                ))}
              </div>
              <div className="action-bar">
                <Button
                  size="sm"
                  variant="soft"
                  onClick={() => setSelected((lower.layers || []).map((m) => m.layer))}
                >
                  全选
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setSelected([])}>
                  清空
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  onClick={onDelete}
                  loading={busy === 'delete'}
                  disabled={!!busy || selected.length === 0}
                >
                  删除选中层
                </Button>
              </div>
            </>
          ) : (
            <Text variant="caption" tone="subtle">
              选中下部四边界后点右上角「读取下部边界」，再勾选要删除的层。
            </Text>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="操作记录" description="读取 / 镜像 / 删除的逐条反馈" />
        <CardBody>
          <LogPanel lines={log} onClear={() => setLog([])} />
        </CardBody>
      </Card>
    </>
  )
}

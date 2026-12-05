import { useMemo, useState } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Grid,
  Page,
  PageHeader,
  Stat,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'
import type { TableColumn } from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type {
  CoreSlotAction,
  CoreSlotRow,
  CoreSlotScan,
  PageProps,
} from '../types'

export default function CoreSlotPage({ setStatus, setStatusError }: PageProps) {
  const [scan, setScan] = useState<CoreSlotScan | null>(null)
  const [rows, setRows] = useState<CoreSlotRow[]>([])
  const [busy, setBusy] = useState<'' | 'scan' | 'create' | 'delete' | 'delete_overlay'>('')
  const [log, setLog] = useState<string[]>([])

  const missing = useMemo(() => rows.filter((r) => !r.has_cutout), [rows])
  const existing = useMemo(() => rows.filter((r) => r.has_cutout), [rows])
  const overlayExisting = useMemo(
    () => rows.filter((r) => r.has_overlay !== false),
    [rows],
  )

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在读取选中样例并搜寻全板相似闭合线 …')
    try {
      const r = await api.post<CoreSlotScan>('/api/coreslot/scan')
      setScan(r)
      setRows(r.rows || [])
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(
        `搜寻完成：${r.summary.total} 个相似图形（已建 ${r.summary.existing} / 未建 ${r.summary.missing}）`,
      )
      toast.success(
        `搜寻完成：${r.summary.total} 个（已建 ${r.summary.existing} / 未建 ${r.summary.missing}）`,
      )
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 搜寻失败：${msg}`])
      setStatusError(msg)
      toast.danger(`搜寻失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onCreate = async () => {
    if (!missing.length) return
    setBusy('create')
    setStatus(`正在为 ${missing.length} 个未建图形增加 board cutout …`)
    try {
      const r = await api.post<CoreSlotAction>('/api/coreslot/create', {
        ids: missing.map((x) => x.id),
      })
      setRows(r.rows || [])
      setScan((s) => (s ? { ...s, summary: r.summary } : s))
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `增加完成：新增 ${r.created ?? 0}，跳过 ${r.skipped ?? 0}，失败 ${
        r.failed ?? 0
      }`
      setStatus(msg)
      if (r.failed) toast.warning(msg)
      else toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 增加失败：${msg}`])
      setStatusError(msg)
      toast.danger(`增加失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onDelete = async () => {
    if (!existing.length) return
    const ok = await confirm({
      title: '删除 board cutout',
      description: `将从当前 PCB 删除 ${existing.length} 个已建立的 board cutout。\n此操作会直接修改设计，是否继续？`,
      confirmText: '删除',
    })
    if (!ok) return

    setBusy('delete')
    setStatus(`正在删除 ${existing.length} 个 board cutout …`)
    try {
      const r = await api.post<CoreSlotAction>('/api/coreslot/delete', {
        ids: existing.map((x) => x.id),
      })
      setRows(r.rows || [])
      setScan((s) => (s ? { ...s, summary: r.summary } : s))
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `删除完成：删除 ${r.deleted ?? 0}，跳过 ${r.missing ?? 0}，失败 ${
        r.failed ?? 0
      }`
      setStatus(msg)
      if (r.failed) toast.warning(msg)
      else toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 删除失败：${msg}`])
      setStatusError(msg)
      toast.danger(`删除失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onDeleteOverlay = async () => {
    if (!overlayExisting.length) return
    const totalTracks = overlayExisting.reduce((s, r) => s + (r.track_count ?? 0), 0)
    const totalArcs = overlayExisting.reduce((s, r) => s + (r.arc_count ?? 0), 0)
    const totalEdges = overlayExisting.reduce((s, r) => s + r.edges, 0)
    const detail =
      totalTracks + totalArcs > 0
        ? `共 ${totalTracks} 条 Track + ${totalArcs} 条 Arc`
        : `共 ${totalEdges} 段线段`
    const ok = await confirm({
      title: '删除 TopOverlay 闭合线',
      description: `将从当前 PCB 删除 ${overlayExisting.length} 组 TopOverlay 闭合线（${detail}）。\n仅删除无器件的自由丝印线段，不会影响器件封装丝印。此操作会直接修改设计，是否继续？`,
      confirmText: '删除',
    })
    if (!ok) return

    setBusy('delete_overlay')
    setStatus(`正在删除 ${overlayExisting.length} 组 TopOverlay 闭合线 …`)
    try {
      const r = await api.post<CoreSlotAction>('/api/coreslot/delete-overlay', {
        ids: overlayExisting.map((x) => x.id),
      })
      setRows(r.rows || [])
      setScan((s) => (s ? { ...s, summary: r.summary } : s))
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `删除 TopOverlay 完成：${r.deleted_loops ?? 0} 组（${
        r.deleted_tracks ?? 0
      } Track + ${r.deleted_arcs ?? 0} Arc），跳过 ${r.skipped ?? 0}，失败 ${
        r.failed ?? 0
      }`
      setStatus(msg)
      if (r.failed) toast.warning(msg)
      else toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 删除 TopOverlay 失败：${msg}`])
      setStatusError(msg)
      toast.danger(`删除 TopOverlay 失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const columns: TableColumn<CoreSlotRow>[] = [
    { key: 'id', header: '序号', width: 64 },
    {
      key: 'center',
      header: '中心 (mm)',
      width: 150,
      render: (r) => (
        <span className="num">
          ({r.center[0].toFixed(2)}, {r.center[1].toFixed(2)})
        </span>
      ),
    },
    {
      key: 'size',
      header: '尺寸 (mm)',
      width: 150,
      render: (r) => (
        <span className="num">
          {r.size[0].toFixed(2)} × {r.size[1].toFixed(2)}
        </span>
      ),
    },
    {
      key: 'edges',
      header: '段数 (T/A)',
      width: 96,
      align: 'end',
      render: (r) =>
        r.track_count !== undefined && r.arc_count !== undefined ? (
          <span className="num">
            {r.edges} ({r.track_count}T+{r.arc_count}A)
          </span>
        ) : (
          <span className="num">{r.edges}</span>
        ),
    },
    {
      key: 'closed',
      header: '闭合',
      width: 72,
      render: (r) =>
        r.closed ? (
          <Badge tone="success" variant="soft">是</Badge>
        ) : (
          <Badge tone="neutral" variant="soft">否</Badge>
        ),
    },
    {
      key: 'overlay',
      header: 'TopOverlay',
      width: 108,
      render: (r) =>
        r.has_overlay !== false ? (
          <Badge tone="accent" variant="soft">存在</Badge>
        ) : (
          <Badge tone="neutral" variant="soft">已删</Badge>
        ),
    },
    {
      key: 'status',
      header: 'board cutout',
      width: 112,
      render: (r) =>
        r.has_cutout ? (
          <Badge tone="success" variant="soft">已建</Badge>
        ) : (
          <Badge tone="warning" variant="soft">未建</Badge>
        ),
    },
    {
      key: 'cutout_name',
      header: 'cutout 名称',
      width: '24%',
      render: (r) => <span className="mono">{r.cutout_name || '—'}</span>,
    },
  ]

  return (
    <Page size="full">
      <PageHeader
        title="磁芯挖槽"
        description="先在 Altium 中选中一条 TopOverlay 闭合线作为样例，再搜寻全板相似图形；支持批量增删 board cutout 以及删除对应的 TopOverlay 闭合线（Track+Arc）。"
      />

      <div className="pg-col">
        <Card>
          <CardHeader
            title="相似 TopOverlay 闭合图形"
            description={
              scan
                ? `样例 ${scan.sample.size[0]} × ${scan.sample.size[1]} mm · ${scan.sample.edges} 段 · 文档：${scan.doc || '—'}`
                : '等待搜寻：样例来自 Altium 当前选中对象'
            }
            actions={
              <div className="btn-row">
                <Button
                  size="sm"
                  variant="soft"
                  onClick={onScan}
                  loading={busy === 'scan'}
                  disabled={!!busy}
                >
                  搜寻相似图形
                </Button>
                <Button
                  size="sm"
                  variant="accent"
                  onClick={onCreate}
                  loading={busy === 'create'}
                  disabled={!!busy || !rows.length || !missing.length}
                >
                  增加 board cutout（{missing.length}）
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  onClick={onDelete}
                  loading={busy === 'delete'}
                  disabled={!!busy || !rows.length || !existing.length}
                >
                  删除 board cutout（{existing.length}）
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  onClick={onDeleteOverlay}
                  loading={busy === 'delete_overlay'}
                  disabled={!!busy || !rows.length || !overlayExisting.length}
                >
                  删除 TopOverlay 闭合线（{overlayExisting.length}）
                </Button>
              </div>
            }
          />
          <CardBody>
            <Grid minItemWidth={140} gap={3}>
              <Stat label="相似图形" value={String(rows.length)} variant="card" />
              <Stat
                label="TopOverlay 闭合线"
                value={String(overlayExisting.length)}
                variant="card"
              />
              <Stat
                label="已建 cutout"
                value={String(existing.length)}
                variant="card"
              />
              <Stat
                label="未建 cutout"
                value={String(missing.length)}
                variant="card"
              />
            </Grid>
            <div className="stack-gap" />
            {rows.length ? (
              <Table
                label="磁芯挖槽结果"
                columns={columns}
                data={rows}
                rowKey="id"
                scroll
                maxHeight="min(52vh, 680px)"
              />
            ) : (
              <Text variant="caption" tone="subtle">
                还没有结果。请在 Altium 里选中一条 TopOverlay 闭合线，然后点右上角
                「搜寻相似图形」。
              </Text>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader
            title="操作记录"
            description="搜寻结果、增加/删除的逐条反馈"
          />
          <CardBody>
            <LogPanel lines={log} onClear={() => setLog([])} />
          </CardBody>
        </Card>
      </div>
    </Page>
  )
}

import { useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Page,
  PageHeader,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'

type SummaryRow = {
  type: string
  label: string
  total: number
  unique: number
  extra: number
}

type Group = {
  type: string
  label: string
  layer: string
  net: string
  name: string
  count: number
  at_mm: number[]
}

type Scan = {
  token: string
  total: number
  extra: number
  seconds: number
  summary: SummaryRow[]
  groups: Group[]
  lines?: string[]
}

type Apply = {
  removed: number
  failed: number
  skipped: number
  by_type: { type: string; label: string; removed: number; failed: number }[]
  lines: string[]
}

const TYPES = [
  { id: 'polygon', label: '铺铜' },
  { id: 'cutout', label: 'Cutout' },
  { id: 'fill', label: 'Fill' },
  { id: 'arc', label: 'Arc' },
  { id: 'via', label: '过孔' },
]

export default function DedupPage({ setStatus, setStatusError }: PageProps) {
  const [scan, setScan] = useState<Scan | null>(null)
  const [picked, setPicked] = useState<string[]>(TYPES.map((t) => t.id))
  const [busy, setBusy] = useState<'' | 'scan' | 'apply'>('')
  const [log, setLog] = useState<string[]>([])

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在扫描整板元素，重复项统计中 …')
    try {
      const r = await api.post<Scan>('/api/dedup/scan')
      setScan(r)
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `扫描完成：${r.total} 个元素，重复 ${r.extra} 个（${r.seconds} s）`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onApply = async () => {
    if (!scan) return
    if (!picked.length) {
      toast.danger('请至少选择一种元素类型')
      return
    }
    const labels = TYPES.filter((t) => picked.includes(t.id))
      .map((t) => t.label)
      .join('、')
    const ok = await confirm({
      title: '执行元素去重',
      description:
        `将在 ${labels} 中，把完全重合的元素删到只剩一个，` +
        `共 ${scan.extra} 个重复对象待删除（只处理勾选的类型）。\n` +
        '删除是逐个定位的，耗时与重复数量成正比。此操作会直接修改 PCB，是否继续？',
      confirmText: '去重',
    })
    if (!ok) return
    setBusy('apply')
    setStatus('正在删除重复元素 …')
    try {
      const r = await api.post<Apply>('/api/dedup/apply', {
        token: scan.token,
        types: picked,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      const msg =
        `去重完成：删除 ${r.removed} 个重复元素` +
        (r.failed ? `，失败 ${r.failed}` : '') +
        (r.skipped ? `，跳过 ${r.skipped}` : '')
      setStatus(msg)
      toast.success(msg)
      setScan(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 去重失败：${msg}`])
      setStatusError(msg)
      toast.danger(`去重失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="元素去重"
        description="整板扫描铺铜 / cutout / fill / arc / 过孔，把同层完全重合的元素删到只剩一个"
      />
      <div className="pg-col">
        <Card>
          <CardHeader
            title="扫描与去重"
            description="判重按几何：铺铜比轮廓点，cutout/fill 比包围盒，arc 比圆心半径角度，过孔比坐标尺寸孔径"
            actions={
              <div className="btn-row">
                <Button
                  size="sm"
                  variant="soft"
                  onClick={onScan}
                  loading={busy === 'scan'}
                  disabled={!!busy}
                >
                  扫描整板
                </Button>
                <Button
                  size="sm"
                  variant="accent"
                  onClick={onApply}
                  loading={busy === 'apply'}
                  disabled={!!busy || !scan || !scan.extra}
                >
                  执行去重
                </Button>
              </div>
            }
          />
          <CardBody>
            <Text variant="caption" tone="subtle" className="hint-text">
              1. 点「扫描整板」统计重复项（只读）；2. 勾选要处理的类型；
              3. 点「执行去重」——每组只保留第一个，其余删除。
              铺铜/fill/cutout 的距离按包围盒计算，若探针点上还压着别的同类元素会跳过并提示。
            </Text>

            <div className="stack-gap" />
            <span className="section-label">处理类型</span>
            <div className="btn-row">
              {TYPES.map((t) => (
                <Button
                  key={t.id}
                  size="sm"
                  variant={picked.includes(t.id) ? 'accent' : 'outline'}
                  onClick={() =>
                    setPicked((cur) =>
                      cur.includes(t.id)
                        ? cur.filter((x) => x !== t.id)
                        : [...cur, t.id],
                    )
                  }
                >
                  {t.label}
                </Button>
              ))}
            </div>

            <div className="stack-gap" />
            {scan ? (
              <>
                <Table
                  label="按类型统计"
                  columns={[
                    { key: 'label', header: '类型' },
                    { key: 'total', header: '总数' },
                    { key: 'unique', header: '唯一' },
                    { key: 'extra', header: '重复' },
                  ]}
                  data={scan.summary.map((r) => ({
                    label: r.label,
                    total: String(r.total),
                    unique: String(r.unique),
                    extra: String(r.extra),
                    key: r.type,
                  }))}
                  rowKey={(r) => r.key}
                  maxHeight={220}
                  scroll
                />

                <div className="stack-gap" />
                <span className="section-label">
                  重复组（{scan.groups.length} 组，共 {scan.extra} 个多余对象）
                </span>
                <Table
                  label="重复组"
                  columns={[
                    { key: 'label', header: '类型' },
                    { key: 'layer', header: '层' },
                    { key: 'net', header: '网络' },
                    { key: 'count', header: '份数' },
                    { key: 'at', header: '位置 mm' },
                    { key: 'name', header: '名称' },
                  ]}
                  data={scan.groups.map((g, i) => ({
                    label: g.label,
                    layer: g.layer || '—',
                    net: g.net || '—',
                    count: `${g.count} 份`,
                    at: g.at_mm.join(' ~ '),
                    name: g.name || '—',
                    key: `${i}`,
                  }))}
                  rowKey={(r) => r.key}
                  maxHeight={360}
                  scroll
                />
              </>
            ) : (
              <Text variant="caption" tone="subtle">
                还没有扫描结果。点右上角「扫描整板」开始（整板读取约 10–15 s）。
              </Text>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="操作记录" description="扫描统计与删除结果" />
          <CardBody>
            <LogPanel lines={log} onClear={() => setLog([])} />
          </CardBody>
        </Card>
      </div>
    </Page>
  )
}

import { useCallback, useEffect, useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Grid,
  Page,
  PageHeader,
  Select,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'

type JsonFile = { name: string; path: string }
type QcFace = {
  id: string
  block: string
  side: string
  label: string
  count: number
}
type BlocksReply = {
  json_path: string
  board_path: string
  exported_at: string
  blocks: QcFace[]
}
type SwapReply = { lines: string[]; pairs: number; max_error_mil: number }

export default function QCSwapPage({ setStatus, setStatusError, active }: PageProps) {
  const [jsons, setJsons] = useState<JsonFile[]>([])
  const [jsonPath, setJsonPath] = useState('')
  const [meta, setMeta] = useState<BlocksReply | null>(null)
  const [source1, setSource1] = useState('')
  const [source2, setSource2] = useState('')
  const [busy, setBusy] = useState(false)
  const [log, setLog] = useState<string[]>([])

  const loadJsons = useCallback(async () => {
    try {
      const r = await api.get<{ files: JsonFile[] }>('/api/qcswap/jsons')
      setJsons(r.files || [])
      if (r.files?.length) {
        setJsonPath((cur) => cur || r.files[0].path)
      }
    } catch (e) {
      setStatusError(errText(e))
    }
  }, [setStatusError])

  const loadBlocks = useCallback(async (path: string) => {
    if (!path) return
    try {
      const r = await api.get<BlocksReply>(
        `/api/qcswap/blocks?path=${encodeURIComponent(path)}`,
      )
      setMeta(r)
      const opts = r.blocks || []
      setSource1(opts[0]?.id || '')
      setSource2(opts[1]?.id || '')
      setStatus(`已读取 ${opts.length} 个 QC 面`)
    } catch (e) {
      setMeta(null)
      setStatusError(errText(e))
    }
  }, [setStatus, setStatusError])

  useEffect(() => {
    if (active) loadJsons()
  }, [active, loadJsons])

  useEffect(() => {
    if (jsonPath) loadBlocks(jsonPath)
  }, [jsonPath, loadBlocks])

  const onSwap = async () => {
    if (!meta) return
    if (!source1 || !source2 || source1 === source2) {
      toast.danger('请选择两个不同的 QC 面')
      return
    }
    const a = meta.blocks.find((x) => x.id === source1)
    const b = meta.blocks.find((x) => x.id === source2)
    const ok = await confirm({
      title: '交换 QC 面',
      description:
        `${a?.label} ↔ ${b?.label}\n` +
        '将按平移对应交换两面器件，并保留目标位置原来的层和旋转。\n' +
        '注意：只交换几何位置，不交换网络；可能出现 DRC 短路。是否继续？',
      confirmText: '执行交换',
    })
    if (!ok) return
    setBusy(true)
    setStatus('正在交换 QC 面 …')
    try {
      const r = await api.post<SwapReply>('/api/qcswap/swap', {
        json_path: meta.json_path,
        source1,
        source2,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      const done = `已完成 QC 块交换：${r.pairs} 对，最大偏差 ${r.max_error_mil} mil`
      setLog((l) => [...l, `✅ ${done}`])
      setStatus(done)
      toast.success(done)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 交换失败：${msg}`])
      setStatusError(msg)
      toast.danger(`交换失败：${msg}`)
    } finally {
      setBusy(false)
    }
  }

  const options = (meta?.blocks || []).map((x) => ({
    value: x.id,
    label: `${x.label}（${x.count}）`,
  }))
  const jsonOptions = jsons.map((x) => ({ value: x.path, label: x.name }))

  return (
    <Page size="full">
      <PageHeader
        title="QC 块交换"
        description="导入布局 JSON，选择两个 QC 面，按平移对应交换器件位置"
      />
      <div className="pg-grid pg-grid--2">
        <div className="pg-col">
          <Card>
            <CardHeader
              title="选择交换面"
              description="左右两个下拉框分别选择 QC 块的 Top/Bottom 面"
              actions={
                <Button size="sm" variant="soft" onClick={loadJsons} disabled={busy}>
                  刷新 JSON 列表
                </Button>
              }
            />
            <CardBody>
              <Field label="布局 JSON">
                <Select
                  value={jsonPath}
                  options={jsonOptions}
                  disabled={busy || !jsons.length}
                  onChange={(v) => setJsonPath(v)}
                />
              </Field>
              <div className="stack-gap" />
              <Text variant="caption" tone="subtle" className="mono">
                {meta?.board_path || '选择 JSON 后显示对应 PcbDoc'}
              </Text>
              <div className="stack-gap" />
              <Grid minItemWidth={180} gap={4}>
                <Field label="交换源 1">
                  <Select
                    value={source1}
                    options={options}
                    disabled={busy || !options.length}
                    onChange={(v) => setSource1(v)}
                  />
                </Field>
                <Field label="交换源 2">
                  <Select
                    value={source2}
                    options={options}
                    disabled={busy || !options.length}
                    onChange={(v) => setSource2(v)}
                  />
                </Field>
              </Grid>
              <div className="action-bar">
                <Button
                  size="sm"
                  variant="accent"
                  onClick={onSwap}
                  loading={busy}
                  disabled={busy || !source1 || !source2 || source1 === source2}
                >
                  执行交换
                </Button>
                <Text variant="caption" tone="subtle">
                  仅几何交换，不改网络
                </Text>
              </div>
            </CardBody>
          </Card>
        </div>

        <div className="pg-col">
          <Card>
            <CardHeader title="操作记录" description="JSON 读取与 QC 面交换结果" />
            <CardBody>
              <LogPanel lines={log} onClear={() => setLog([])} />
            </CardBody>
          </Card>
        </div>
      </div>
    </Page>
  )
}

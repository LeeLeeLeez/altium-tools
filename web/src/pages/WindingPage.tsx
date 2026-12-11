import { useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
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
import type { PageProps, WindingApply, WindingDelete, WindingScan } from '../types'
import LowerWindingPanel from './LowerWindingPanel'
import GCWindingPanel from './GCWindingPanel'
import PrimaryWindingPanel from './PrimaryWindingPanel'

type Sub = 'upper' | 'lower' | 'other' | 'gc' | 'primary'

const SUBS: { id: Sub; title: string; hint: string }[] = [
  { id: 'upper', title: '上绕线柱单元', hint: '选 4 条 TopOverlay 边界线 → 识别范围 → 复制到对应层' },
  { id: 'lower', title: 'G-A/D副边绕组下绕线柱', hint: '下绕线柱流程：Vout_6V 过孔镜像，其他过孔平移' },
  { id: 'other', title: 'G-B/C副边绕组下绕线柱', hint: '下绕线柱流程：驱动块附近过孔与 Top/Bot 铺铜镜像，其余平移' },
  { id: 'gc', title: 'G-C/D上下绕线柱', hint: '四边界扫描后按两颗电阻的 X 位移复制，含网络映射' },
  { id: 'primary', title: '原边绕组复制', hint: '选 4 条 TopOverlay 边界线 → 识别铺铜(SWA/SWB)/cutout/arc/fill → L3-L6 复制到 L11-L14' },
]

export default function WindingPage({ setStatus, setStatusError }: PageProps) {
  const [sub, setSub] = useState<Sub>('upper')
  const [info, setInfo] = useState<WindingScan | null>(null)
  const [busy, setBusy] = useState<'' | 'scan' | 'apply' | 'delete'>('')
  const [log, setLog] = useState<string[]>([])
  const [selectedLayers, setSelectedLayers] = useState<string[]>([])

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在识别绕组范围与层映射 …')
    try {
      const r = await api.post<WindingScan>('/api/winding/scan', {
        boundary_only: true,
        exclude_p_layers: true,
      })
      setInfo(r)
      setSelectedLayers([])
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`识别完成：X ${r.range_mm?.[0]} ~ ${r.range_mm?.[2]} mm，待复制 ${r.copy_count ?? 0} 个`)
      toast.success(`识别完成：${r.elements?.length ?? 0} 个待复制元素`)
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
    if (!info) return
    const ok = await confirm({
      title: '执行绕组复制',
      description:
        `将按识别结果复制 ${info.elements.length} 个元素到对应层，` +
        `同坐标直接复制。此操作会直接修改 PCB，是否继续？`,
      confirmText: '执行复制',
    })
    if (!ok) return
    setBusy('apply')
    setStatus('正在复制绕组元素 …')
    try {
      const r = await api.post<WindingApply>('/api/winding/apply', { token: info.token })
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`复制完成：铺铜 ${r.created_polygons}，fill ${r.created_fills}`)
      toast.success(`复制完成：铺铜 ${r.created_polygons}，fill ${r.created_fills}`)
      setInfo(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 复制失败：${msg}`])
      setStatusError(msg)
      toast.danger(`复制失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onDelete = async () => {
    if (!info || selectedLayers.length === 0) return
    const labels = selectedLayers
      .map((l) => info.layers.find((m) => m.layer === l)?.layer_label || l)
      .join(' / ')
    const ok = await confirm({
      title: '删除选中层元素',
      description:
        `将删除 ${labels} 上绕组范围内的铺铜/fill，并同步删除对应目标层副本。\n` +
        `此操作会直接修改 PCB，是否继续？`,
      confirmText: '删除',
    })
    if (!ok) return
    setBusy('delete')
    setStatus(`正在删除 ${labels} …`)
    try {
      const r = await api.post<WindingDelete>('/api/winding/delete', {
        layers: selectedLayers,
        token: info.token,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      toast.success('删除完成')
      setStatus('删除完成，正在重新识别 …')
      await onScan()
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 删除失败：${msg}`])
      setStatusError(msg)
      toast.danger(`删除失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="绕组矩阵绘制"
        description="按 TopOverlay 四边界识别绕组范围，把 Top/L1-B/L2-A 的铺铜与 fill 复制到对应层。"
      />

      <div className="pg-col">
        <Segmented
          value={sub}
          block
          options={SUBS.map((s) => ({ value: s.id, label: s.title }))}
          onChange={(v) => setSub(v as Sub)}
        />

        {sub === 'upper' ? (
          <>
            <Card>
              <CardHeader
                title="上绕线柱单元"
                description={SUBS[0].hint}
                actions={
                  <div className="btn-row">
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={onScan}
                      loading={busy === 'scan'}
                      disabled={!!busy}
                    >
                      识别范围与复制计划
                    </Button>
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={onApply}
                      loading={busy === 'apply'}
                      disabled={!!busy || !info}
                    >
                      执行复制
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <Text variant="caption" tone="subtle" className="hint-text">
                  1. 在 Altium 里同时选中 4 条 <b>TopOverlay 边界线</b>，围成需要复制的矩形区域；
                  2. 点「识别范围与复制计划」；3. 核对范围与元素清单；4. 点「执行复制」。
                </Text>

                <div className="stack-gap" />
                {info ? (
                  <>
                    <Grid minItemWidth={150} gap={3}>
                      <Stat variant="card" label="识别方式" value="TopOverlay 四边界" />
                      <Stat
                        variant="card"
                        label="范围 X (mm)"
                        value={`${info.range_mm?.[0]} ~ ${info.range_mm?.[2]}`}
                      />
                      <Stat
                        variant="card"
                        label="范围 Y (mm)"
                        value={`${info.range_mm?.[1]} ~ ${info.range_mm?.[3]}`}
                      />
                      <Stat
                        variant="card"
                        label="范围内元素"
                        value={String(info.elements?.length ?? 0)}
                      />
                      <Stat
                        variant="card"
                        label="待复制"
                        value={String(info.copy_count ?? 0)}
                      />
                    </Grid>

                    <div className="stack-gap" />
                    <span className="section-label">层映射</span>
                    <Table
                      label="层映射"
                      columns={[
                        { key: 'src', header: '源层' },
                        { key: 'dst', header: '目标层' },
                      ]}
                      data={(info.mapping || []).map((m) => ({
                        src: m.source_label,
                        dst: m.destinations.map((d) => d.label).join(' / '),
                      }))}
                      rowKey={(r) => r.src}
                      maxHeight={240}
                      scroll
                    />

                    <div className="stack-gap" />
                    <span className="section-label">待复制元素</span>
                    <Table
                      label="待复制元素"
                      columns={[
                        { key: 'type', header: '类型' },
                        { key: 'name', header: '名称' },
                        { key: 'layer', header: '源层' },
                        { key: 'net', header: '网络' },
                        { key: 'bbox', header: '范围 mm' },
                      ]}
                      data={(info.elements || []).map((e, i) => ({
                        type: e.type === 'polygon' ? '铺铜' : 'Fill',
                        name: e.name,
                        layer: e.layer_label,
                        net: e.net || '—',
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
                    还没有识别结果。选中 4 条 TopOverlay 边界线后点右上角「识别范围与复制计划」。
                  </Text>
                )}
              </CardBody>
            </Card>

            {info ? (
              <Card>
                <CardHeader
                  title="按层删除"
                  description="勾选源层后删除该层在绕组范围内的铺铜/fill，并同步删除目标层副本"
                />
                <CardBody>
                  <div className="switch-list">
                    {(info.layers || []).map((m) => (
                      <div key={m.layer} className="switch-row">
                        <Switch
                          checked={selectedLayers.includes(m.layer)}
                          onChange={(v) =>
                            setSelectedLayers((cur) =>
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
                      onClick={() => setSelectedLayers((info.layers || []).map((m) => m.layer))}
                    >
                      全选
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setSelectedLayers([])}>
                      清空
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      onClick={onDelete}
                      loading={busy === 'delete'}
                      disabled={!!busy || selectedLayers.length === 0}
                    >
                      删除选中层
                    </Button>
                  </div>
                </CardBody>
              </Card>
            ) : null}

            <Card>
              <CardHeader title="操作记录" description="识别与复制的逐条反馈" />
              <CardBody>
                <LogPanel lines={log} onClear={() => setLog([])} />
              </CardBody>
            </Card>
          </>
        ) : sub === 'lower' ? (
          <LowerWindingPanel
            variant="ga_d"
            setStatus={setStatus}
            setStatusError={setStatusError}
          />
        ) : sub === 'other' ? (
          <LowerWindingPanel
            variant="gb_c"
            setStatus={setStatus}
            setStatusError={setStatusError}
          />
        ) : sub === 'gc' ? (
          <GCWindingPanel
            setStatus={setStatus}
            setStatusError={setStatusError}
          />
        ) : (
          <PrimaryWindingPanel
            setStatus={setStatus}
            setStatusError={setStatusError}
          />
        )}
      </div>
    </Page>
  )
}

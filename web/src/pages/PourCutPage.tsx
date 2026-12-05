import { useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Grid,
  NumberInput,
  Page,
  PageHeader,
  Segmented,
  Stat,
  Switch,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type {
  PageProps,
  PourCutApply,
  PourCutInfo,
  SlitApply,
  SlitScan,
} from '../types'

type Tab = 'merge' | 'slit'
type Busy = '' | 'scan' | 'apply' | 'slit-scan' | 'slit-apply'

export default function PourCutPage({ setStatus, setStatusError }: PageProps) {
  const [tab, setTab] = useState<Tab>('merge')
  const [busy, setBusy] = useState<Busy>('')
  const [log, setLog] = useState<string[]>([])

  const [info, setInfo] = useState<PourCutInfo | null>(null)

  const [slits, setSlits] = useState<SlitScan | null>(null)
  const [xMm, setXMm] = useState<number | undefined>(undefined)
  const [widthMm, setWidthMm] = useState(0.254)
  const [repour, setRepour] = useState(false)

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在读取选中的铺铜与 cutout …')
    try {
      const r = await api.post<PourCutInfo>('/api/pourcut/scan')
      setInfo(r)
      setLog((l) => [...l, ...(r.lines || [])])
      const n = r.slits ?? 0
      const modeText = n
        ? `${n} 个闭合挖空各开一条细缝后并入`
        : `${r.cutouts.length} 个挖空并入外轮廓`
      setStatus(`检查通过：${r.pour.name}，${modeText}`)
      toast.success(`检查通过：${r.pour.name}，${modeText}`)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 检查失败：${msg}`])
      setStatusError(msg)
      toast.danger(`检查失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onApply = async () => {
    if (!info) return
    const n = info.slits ?? 0
    const ok = await confirm({
      title: '合并挖空到铺铜',
      description:
        `将把 ${info.cutouts.length} 个 Polygon Cutout 合并进 ${info.pour.name} 的轮廓，` +
        '删除这些 cutout，并按新轮廓重建铺铜。' +
        (n ? `\n其中 ${n} 个闭合挖空会各开一条极细缝引出到铺铜边缘。` : '') +
        '\n此操作会直接修改 PCB，是否继续？',
      confirmText: '合并',
    })
    if (!ok) return

    setBusy('apply')
    setStatus('正在合并挖空并重建铺铜 …')
    try {
      const r = await api.post<PourCutApply>('/api/pourcut/apply')
      setLog((l) => [...l, ...(r.lines || [])])
      const done = `合并完成：${r.pour}，${r.vertices} 个顶点`
      setStatus(done)
      toast.success(done)
      setInfo(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 合并失败：${msg}`])
      setStatusError(msg)
      toast.danger(`合并失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onSlitScan = async () => {
    setBusy('slit-scan')
    setStatus('正在读取选中铺铜上的挖空 …')
    try {
      const r = await api.post<SlitScan>('/api/pourcut/slits/scan')
      setSlits(r)
      setLog((l) => [...l, ...(r.lines || [])])
      const straight = (r.slits || []).filter((s) => s.straight).length
      const msg = `${r.pour.name}：细长挖空 ${straight} 条`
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

  const onSlitApply = async () => {
    if (!slits) return
    if (xMm == null || Number.isNaN(xMm)) {
      toast.danger('先填 x 坐标（mm）')
      return
    }
    const ok = await confirm({
      title: '统一缝宽',
      description:
        `将在 ${slits.pour.name} 上找 x = ${xMm} mm 附近的那条缝，把缝宽改成 ${widthMm} mm：` +
        '轮廓缝会按新缝宽重建整块铺铜；cutout 缝会删除后放回一条新矩形。' +
        '\n此操作会直接修改 PCB，是否继续？',
      confirmText: '执行',
    })
    if (!ok) return

    setBusy('slit-apply')
    setStatus('正在统一缝宽 …')
    try {
      const r = await api.post<SlitApply>('/api/pourcut/slits/apply', {
        x_mm: xMm,
        width_mm: widthMm,
        repour,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      const done =
        r.changed === false
          ? `未改动：缝宽已是 ${r.old_width_mm} mm 的标准矩形`
          : `缝宽已统一：${r.old_width_mm} → ${r.width_mm} mm（x=${r.x_mm}）`
      setStatus(done)
      toast.success(done)
      setSlits(null)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 缝宽失败：${msg}`])
      setStatusError(msg)
      toast.danger(`缝宽失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="铺铜挖空"
        description="合并选中的 Polygon Cutout，或把某条缝（轮廓里合并出来的缝 / cutout）的缝宽统一到指定值。"
      />

      <div className="pg-col">
        <Segmented
          value={tab}
          block
          options={[
            { value: 'merge', label: '合并挖空' },
            { value: 'slit', label: '缝宽指定' },
          ]}
          onChange={(v) => setTab(v as Tab)}
        />

        <div className="pg-grid pg-grid--2">
          <div className="pg-col">
            {tab === 'merge' ? (
              <Card>
                <CardHeader
                  title="合并挖空"
                  description="铺铜与 cutout 必须同层；执行后删除 cutout，并按新轮廓重建铺铜"
                  actions={
                    <div className="btn-row">
                      <Button
                        size="sm"
                        variant="soft"
                        onClick={onScan}
                        loading={busy === 'scan'}
                        disabled={!!busy}
                      >
                        检查选中对象
                      </Button>
                      <Button
                        size="sm"
                        variant="accent"
                        onClick={onApply}
                        loading={busy === 'apply'}
                        disabled={!!busy || !info}
                      >
                        合并挖空到铺铜
                      </Button>
                    </div>
                  }
                />
                <CardBody>
                  <Text variant="caption" tone="subtle" className="hint-text">
                    1. 在 Altium 里选中一个 <b>Polygon 铺铜</b>；2. 按住 Shift 选中{' '}
                    <b>Polygon Pour Cutout</b>（可多个）；3. 点「检查选中对象」确认新轮廓；
                    4. 点「合并挖空到铺铜」：删除 cutout，按新轮廓重建。
                  </Text>

                  <div className="stack-gap" />
                  {info ? (
                    <>
                      <Grid minItemWidth={140} gap={3}>
                        <Stat
                          variant="card"
                          label="铺铜"
                          value={String(info.pour.name || '—')}
                        />
                        <Stat variant="card" label="层" value={String(info.pour.layer)} />
                        <Stat variant="card" label="网络" value={String(info.pour.net || '—')} />
                        <Stat
                          variant="card"
                          label="顶点（前 → 后）"
                          value={`${info.pour.vertices} → ${info.merged_vertices ?? '—'}`}
                        />
                        <Stat
                          variant="card"
                          label="挖空数量"
                          value={String(info.cutouts.length)}
                        />
                        <Stat
                          variant="card"
                          label="细缝引出"
                          value={String(info.slits ?? 0)}
                        />
                      </Grid>

                      <div className="stack-gap" />
                      <Text variant="caption" tone="subtle">
                        铺铜范围 mm：{info.pour.bbox_mm.join(' ~ ')}
                      </Text>
                      <div className="stack-gap" />
                      {info.cutouts.map((c, i) => (
                        <div key={i}>
                          <Text variant="caption" tone="subtle">
                            挖空 {i + 1}：{c.points} 点，范围 mm：{c.bbox_mm.join(' ~ ')}
                          </Text>
                        </div>
                      ))}
                    </>
                  ) : (
                    <Text variant="caption" tone="subtle">
                      还没有检查结果。先选中铺铜和 cutout，再点右上角「检查选中对象」。
                    </Text>
                  )}
                </CardBody>
              </Card>
            ) : (
              <Card>
                <CardHeader
                  title="缝宽指定"
                  description="读取选中铺铜上的缝（含合并 cutout 时留在轮廓里的细缝），按 x 坐标统一缝宽"
                  actions={
                    <div className="btn-row">
                      <Button
                        size="sm"
                        variant="soft"
                        onClick={onSlitScan}
                        loading={busy === 'slit-scan'}
                        disabled={!!busy}
                      >
                        读取铺铜
                      </Button>
                      <Button
                        size="sm"
                        variant="accent"
                        onClick={onSlitApply}
                        loading={busy === 'slit-apply'}
                        disabled={!!busy || !slits}
                      >
                        统一缝宽
                      </Button>
                    </div>
                  }
                />
                <CardBody>
                  <Text variant="caption" tone="subtle" className="hint-text">
                    1. 在 Altium 里只选中要处理的那块 <b>Polygon 铺铜</b>；
                    2. 点「读取铺铜」，确认列出的缝；3. 填 x 坐标与目标缝宽；
                    4. 点「统一缝宽」：轮廓缝按新缝宽重建整块铺铜，cutout 缝则删除后
                    按同中心、同长度放回一条新矩形。
                  </Text>

                  <div className="stack-gap" />
                  <Grid minItemWidth={140} gap={3}>
                    <Field label="x 坐标 (mm)" hint="跨过这个 x 的那条挖空会被处理">
                      <NumberInput
                        value={xMm}
                        step={0.5}
                        precision={3}
                        onChange={(v) => setXMm(v)}
                      />
                    </Field>
                    <Field label="目标缝宽 (mm)" hint="例：0.254">
                      <NumberInput
                        value={widthMm}
                        min={0.01}
                        max={10}
                        step={0.01}
                        precision={3}
                        onChange={(v) => setWidthMm(v)}
                      />
                    </Field>
                    <Field label="完成后重铺" hint="按名称重铺；同名铺铜会一起重铺">
                      <Switch checked={repour} onChange={setRepour} />
                    </Field>
                  </Grid>

                  <div className="stack-gap" />
                  {slits ? (
                    <>
                      <Grid minItemWidth={140} gap={3}>
                        <Stat
                          variant="card"
                          label="铺铜"
                          value={String(slits.pour.name || '—')}
                        />
                        <Stat variant="card" label="层" value={String(slits.pour.layer)} />
                        <Stat
                          variant="card"
                          label="网络"
                          value={String(slits.pour.net || '—')}
                        />
                        <Stat
                          variant="card"
                          label="缝数量"
                          value={String(
                            (slits.slits || []).filter((s) => s.straight).length,
                          )}
                        />
                        <Stat
                          variant="card"
                          label="轮廓顶点"
                          value={String(slits.pour.vertices)}
                        />
                      </Grid>

                      <div className="stack-gap" />
                      <Text variant="caption" tone="subtle">
                        铺铜范围 mm：{slits.pour.bbox_mm.join(' ~ ')}
                      </Text>
                      <div className="stack-gap" />
                      {(slits.slits || []).length ? (
                        (slits.slits || []).map((s, i) => (
                          <div key={i}>
                            <Text variant="caption" tone="subtle">
                              {i + 1}. {s.source === 'outline' ? '轮廓缝' : 'cutout'}｜x{' '}
                              {s.bbox_mm[0]}–{s.bbox_mm[2]}、y {s.bbox_mm[1]}–{s.bbox_mm[3]}{' '}
                              mm｜缝宽 {s.width_mm} mm｜长 {s.length_mm} mm
                              {s.straight ? '' : '｜非直缝，不能统一'}
                            </Text>
                          </div>
                        ))
                      ) : (
                        <Text variant="caption" tone="subtle">
                          这块铺铜上没有细长挖空。
                        </Text>
                      )}
                    </>
                  ) : (
                    <Text variant="caption" tone="subtle">
                      还没有读取结果。选好铺铜后点右上角「读取铺铜」。
                    </Text>
                  )}
                </CardBody>
              </Card>
            )}
          </div>

          <div className="pg-col">
            <Card>
              <CardHeader title="操作记录" description="检查、合并与缝宽的逐条反馈" />
              <CardBody>
                <LogPanel lines={log} onClear={() => setLog([])} />
              </CardBody>
            </Card>
          </div>
        </div>
      </div>
    </Page>
  )
}

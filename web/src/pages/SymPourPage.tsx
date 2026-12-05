import { useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Page,
  PageHeader,
  Segmented,
  Select,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'
import PourAvoidPanel from './PourAvoidPanel'

type SubTab = 'sym' | 'avoid'

type Result = {
  lines: string[]
  axis_mil: number
  vertices: number
  symmetry_error_mil: number
}

export default function SymPourPage({
  setStatus,
  setStatusError,
}: Pick<PageProps, 'setStatus' | 'setStatusError' | 'active'>) {
  const [sub, setSub] = useState<SubTab>('sym')
  const [base, setBase] = useState<'left' | 'right'>('left')
  const [busy, setBusy] = useState(false)
  const [log, setLog] = useState<string[]>([])

  const run = async () => {
    const ok = await confirm({
      title: '调整铺铜对称',
      description:
        `将以${base === 'left' ? '左' : '右'}轮廓为基准，` +
        '把铺铜关于选中竖线镜像重建。\n' +
        '会删除并重新放置选中铺铜，然后 Repour。是否继续？',
      confirmText: '执行调整',
    })
    if (!ok) return
    setBusy(true)
    setStatus('正在按轮廓重建对称铺铜 …')
    try {
      const r = await api.post<Result>('/api/sympour/adjust', { base })
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `对称调整完成：${r.vertices} 个顶点，误差 ${r.symmetry_error_mil} mil`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 调整失败：${msg}`])
      setStatusError(msg)
      toast.danger(`调整失败：${msg}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="铺铜对称调整"
        description={
          sub === 'sym'
            ? '选中一块铺铜和一条竖直 TopOverlay 对称线，按左/右轮廓镜像重建'
            : '读取选中铺铜的自动避让轮廓，计算生成规则几何外形预览，确认后写入 PCB'
        }
      />

      <div className="pg-col">
        <Segmented
          value={sub}
          block
          options={[
            { value: 'sym', label: '对称镜像调整' },
            { value: 'avoid', label: '铺铜避让调整' },
          ]}
          onChange={(v) => setSub(v as SubTab)}
        />

        {sub === 'avoid' ? (
          <PourAvoidPanel setStatus={setStatus} setStatusError={setStatusError} />
        ) : (
          <div className="pg-grid pg-grid--2">
            <div className="pg-col">
              <Card>
                <CardHeader
                  title="操作方式"
                  description="只处理当前选中的一块 Polygon 铺铜，快捷键 Ctrl+点击可多选铺铜和短线"
                />
                <CardBody>
                  <Text variant="caption" tone="subtle" className="hint-text">
                    1. 在 PCB 中选中一块铺铜；2. 按住 Ctrl 再选中一条竖直
                    TopOverlay 线；3. 选择基准轮廓并执行。
                  </Text>
                  <div className="stack-gap" />
                  <Field label="基准轮廓">
                    <Select
                      value={base}
                      options={[
                        { value: 'left', label: '左轮廓（保留左侧，镜像到右侧）' },
                        { value: 'right', label: '右轮廓（保留右侧，镜像到左侧）' },
                      ]}
                      disabled={busy}
                      onChange={(v) => setBase(v as 'left' | 'right')}
                    />
                  </Field>
                  <div className="action-bar">
                    <Button size="sm" variant="accent" onClick={run} loading={busy} disabled={busy}>
                      执行对称调整
                    </Button>
                    <Text variant="caption" tone="subtle">
                      会修改当前 PCB
                    </Text>
                  </div>
                </CardBody>
              </Card>
            </div>

            <div className="pg-col">
              <Card>
                <CardHeader title="操作记录" description="轮廓、对称轴、误差和 Repour 结果" />
                <CardBody>
                  <LogPanel lines={log} onClear={() => setLog([])} />
                </CardBody>
              </Card>
            </div>
          </div>
        )}
      </div>
    </Page>
  )
}

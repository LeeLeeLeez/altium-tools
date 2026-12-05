import { useCallback, useEffect, useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Grid,
  Input,
  Page,
  PageHeader,
  Stat,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps } from '../types'

type Info = {
  json_name: string
  json_path: string
  json_dir: string
  created_at: string
  primary_count: number
  secondary_count: number
  rule: string
  gap_mm: number
  warning?: string
  skipped?: { name: string; reason: string }[]
}
type Rebuild = {
  lines: string[]
  board_path: string
  primary: { count: number }
  secondary: { count: number }
}

export default function NetClassPage({
  setStatus,
  setStatusError,
}: PageProps) {
  const [dir, setDir] = useState('')
  const [info, setInfo] = useState<Info | null>(null)
  const [busy, setBusy] = useState<'' | 'pick' | 'read' | 'rebuild'>('')
  const [log, setLog] = useState<string[]>([])

  // 只读配置里的上次文件夹；不碰 JSON —— 读取是手动的
  useEffect(() => {
    api
      .get<{ config: { netclass_dir?: string } }>('/api/config')
      .then((r) => setDir(r.config?.netclass_dir || ''))
      .catch(() => {})
  }, [])

  const saveDir = useCallback((next: string) => {
    setDir(next)
    setInfo(null)
    api.put('/api/config', { netclass_dir: next }).catch(() => {})
  }, [])

  // 手动输入时只改本地状态：每敲一个字就写配置太吵，读取成功时再落盘
  const onDirInput = (next: string) => {
    setDir(next)
    setInfo(null)
  }

  const pickFolder = async () => {
    setBusy('pick')
    setStatus('正在选择文件夹 …')
    try {
      const r = await api.post<{ path?: string; canceled?: boolean }>(
        '/api/dialog/folder',
        { dir, title: '选择 clearance JSON 文件夹' },
      )
      if (r.canceled || !r.path) setStatus('已取消')
      else {
        saveDir(r.path)
        setStatus(`文件夹：${r.path}`)
      }
    } catch (e) {
      const msg = errText(e)
      setStatusError(msg)
      toast.danger(msg)
    } finally {
      setBusy('')
    }
  }

  const readJson = async () => {
    setBusy('read')
    setStatus('正在读取 clearance JSON …')
    try {
      const q = dir ? `?dir=${encodeURIComponent(dir)}` : ''
      const r = await api.get<Info & { ok: boolean }>(`/api/netclass/info${q}`)
      setInfo(r)
      api.put('/api/config', { netclass_dir: dir }).catch(() => {})
      const msg =
        `已读取 ${r.json_name}：PRIMARY ${r.primary_count}，` +
        `SECONDARY ${r.secondary_count}`
      setLog((l) => [
        ...l,
        `读取 ${r.json_path}`,
        `PRIMARY ${r.primary_count} 个网络，SECONDARY ${r.secondary_count} 个网络`,
      ])
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setInfo(null)
      setLog((l) => [...l, `❌ 读取失败：${msg}`])
      setStatusError(msg)
      toast.danger(`读取失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const rebuild = async () => {
    if (!info) return
    const ok = await confirm({
      title: '重建原/副边 Net Class',
      description:
        `将按 ${info.json_name} 重建 PRIMARY / SECONDARY，` +
        `并恢复 ${info.gap_mm} mm 类间规则。\n` +
        (info.warning ? `⚠ ${info.warning}\n` : '') +
        '只修改当前活动 PCB 的类和规则，不改铜皮。是否继续？',
      confirmText: '重建',
    })
    if (!ok) return
    setBusy('rebuild')
    setStatus('正在重建原/副边 Net Class …')
    try {
      const r = await api.post<Rebuild>('/api/netclass/rebuild', { dir })
      setLog((l) => [...l, ...(r.lines || [])])
      const msg = `已完成：PRIMARY ${r.primary.count}，SECONDARY ${r.secondary.count}，规则 ${info.gap_mm} mm`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 重建失败：${msg}`])
      setStatusError(msg)
      toast.danger(`重建失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="原副边 NetClass"
        description="ECO 后按 clearance JSON 重建 PRIMARY / SECONDARY 与 0.6 mm 规则：先选文件夹，再手动读取"
      />
      <div className="pg-grid pg-grid--2">
        <div className="pg-col">
          <Card>
            <CardHeader
              title="数据来源"
              description="读取文件夹里最新的 VPDB_A4_*.json；不会自动读取"
              actions={
                <div className="btn-row">
                  <Button
                    size="sm"
                    variant="soft"
                    onClick={pickFolder}
                    loading={busy === 'pick'}
                    disabled={!!busy}
                  >
                    选择文件夹
                  </Button>
                  <Button
                    size="sm"
                    variant="soft"
                    onClick={readJson}
                    loading={busy === 'read'}
                    disabled={!!busy}
                  >
                    读取 JSON
                  </Button>
                </div>
              }
            />
            <CardBody>
              <Field
                label="JSON 文件夹"
                hint="留空 = 默认 E:\AI_workspace\clearance_check\json"
              >
                <Input
                  value={dir}
                  placeholder="E:\AI_workspace\clearance_check\json"
                  onChange={onDirInput}
                />
              </Field>

              <div className="stack-gap" />
              {info ? (
                <>
                  <Grid minItemWidth={140} gap={3}>
                    <Stat variant="card" label="PRIMARY" value={String(info.primary_count)} />
                    <Stat
                      variant="card"
                      label="SECONDARY"
                      value={String(info.secondary_count)}
                    />
                    <Stat variant="card" label="规则" value={info.rule} />
                    <Stat variant="card" label="间距" value={`${info.gap_mm} mm`} />
                  </Grid>
                  <div className="stack-gap" />
                  <Text variant="caption" tone="subtle">
                    JSON：{info.json_name}
                    {info.created_at ? `（${info.created_at}）` : ''}
                  </Text>
                  {info.warning ? (
                    <>
                      <div className="stack-gap" />
                      <Text variant="caption" tone="warning">
                        ⚠ {info.warning}
                      </Text>
                    </>
                  ) : null}
                  <div className="action-bar">
                    <Button
                      size="sm"
                      variant="accent"
                      onClick={rebuild}
                      loading={busy === 'rebuild'}
                      disabled={!!busy}
                    >
                      重建 Net Class 与 {info.gap_mm} mm 规则
                    </Button>
                    <Text variant="caption" tone="subtle">
                      只作用于当前活动 PCB
                    </Text>
                  </div>
                </>
              ) : (
                <Text variant="caption" tone="subtle">
                  还没有读取结果。选好文件夹后点右上角「读取 JSON」。
                </Text>
              )}
            </CardBody>
          </Card>
        </div>

        <div className="pg-col">
          <Card>
            <CardHeader title="操作记录" description="读取与重建的逐条反馈" />
            <CardBody>
              <LogPanel lines={log} onClear={() => setLog([])} />
            </CardBody>
          </Card>
        </div>
      </div>
    </Page>
  )
}

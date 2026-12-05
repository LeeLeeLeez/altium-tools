import { useMemo, useState } from 'react'
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Page,
  PageHeader,
  Text,
  confirm,
  toast,
} from 'oink-ui'

import { api, errText } from '../api'
import LogPanel from '../components/LogPanel'
import type { PageProps, PortScan, PortSheet, PortSync } from '../types'

function MindNode({
  sheet,
  childrenMap,
  selected,
  onSelect,
  visited,
  root,
}: {
  sheet: PortSheet
  childrenMap: Map<string, PortSheet[]>
  selected: string
  onSelect: (p: string) => void
  visited: Set<string>
  root?: boolean
}) {
  const kids = childrenMap.get(sheet.file_name) || []
  const nextVisited = new Set(visited)
  nextVisited.add(sheet.file_name)
  const shownKids = kids.filter((k) => !nextVisited.has(k.file_name))

  return (
    <div className="mm-row">
      <button
        type="button"
        className={`mm-node${selected === sheet.file_path ? ' sel' : ''}${root ? ' root' : ''}`}
        onClick={() => onSelect(sheet.file_path)}
      >
        <div className="mm-name">{sheet.file_name}</div>
        <div className="mm-meta">
          父图 {sheet.parent_count} · Port {sheet.port_count}
        </div>
        <span className="mm-badge">Port {sheet.port_count}</span>
      </button>

      {shownKids.length > 0 && (
        <div className="mm-children">
          {shownKids.map((k) => (
            <div className="mm-child" key={k.file_path}>
              <MindNode
                sheet={k}
                childrenMap={childrenMap}
                selected={selected}
                onSelect={onSelect}
                visited={nextVisited}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export default function PortSyncPage({ setStatus, setStatusError }: PageProps) {
  const [scanInfo, setScanInfo] = useState<PortScan | null>(null)
  const [selected, setSelected] = useState<string>('')
  const [busy, setBusy] = useState<'' | 'scan' | 'sync'>('')
  const [log, setLog] = useState<string[]>([])

  const tree = useMemo(() => {
    const sheets = scanInfo?.sheets || []
    const childrenMap = new Map<string, PortSheet[]>()
    for (const s of sheets) {
      for (const p of s.parents) {
        const list = childrenMap.get(p.file_name) || []
        list.push(s)
        childrenMap.set(p.file_name, list)
      }
    }
    let roots = sheets.filter((s) => s.parent_count === 0)
    if (roots.length === 0) roots = sheets.slice(0, 1)
    return { childrenMap, roots }
  }, [scanInfo])

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在扫描工程父子图结构 …')
    try {
      const r = await api.post<PortScan>('/api/schport/scan')
      setScanInfo(r)
      setSelected('')
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`扫描完成：${r.sheets.length} 个 SchDoc`)
      toast.success(`扫描完成：${r.sheets.length} 个 SchDoc`)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onSync = async () => {
    const child = scanInfo?.sheets.find((s) => s.file_path === selected)
    if (!child) return
    const ok = await confirm({
      title: '同步父图 sheet symbol',
      description:
        `将按 ${child.file_name} 的 port 更新所有父图：` +
        `缺 entry 的补、子图删除的 port 对应 entry 删除。\n是否继续？`,
      confirmText: '同步',
    })
    if (!ok) return
    setBusy('sync')
    setStatus(`正在同步 ${child.file_name} 的父图 …`)
    try {
      const r = await api.post<PortSync>('/api/schport/sync', {
        child_path: child.file_path,
      })
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`同步完成：新增 ${r.added}，删除 ${r.deleted}`)
      toast.success(`同步完成：新增 ${r.added}，删除 ${r.deleted}`)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 同步失败：${msg}`])
      setStatusError(msg)
      toast.danger(`同步失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const selectedSheet = scanInfo?.sheets.find((s) => s.file_path === selected)

  return (
    <Page size="full">
      <PageHeader
        title="port 父子图同步"
        description="思维导图查看工程调用结构；点击子图节点，再按它的 port 增删父图 sheet symbol 的 entry。"
      />

      <div className="pg-col">
        <Card>
          <CardHeader
            title="工程父子图结构"
            description={
              selectedSheet
                ? `已选：${selectedSheet.file_name}（Port ${selectedSheet.port_count}）`
                : '点击节点选择要同步的子图'
            }
            actions={
              <div className="btn-row">
                <Button size="sm" variant="soft" onClick={onScan} loading={busy === 'scan'} disabled={!!busy}>
                  扫描工程
                </Button>
                <Button
                  size="sm"
                  variant="accent"
                  onClick={onSync}
                  loading={busy === 'sync'}
                  disabled={!!busy || !selectedSheet || selectedSheet.parent_count === 0}
                >
                  同步选中子图的父图
                </Button>
              </div>
            }
          />
          <CardBody>
            {scanInfo && tree.roots.length > 0 ? (
              <div className="sch-canvas sch-canvas--center">
                <div className="mm-roots">
                  {tree.roots.map((r) => (
                    <MindNode
                      key={r.file_path}
                      sheet={r}
                      childrenMap={tree.childrenMap}
                      selected={selected}
                      onSelect={setSelected}
                      visited={new Set()}
                      root
                    />
                  ))}
                </div>
              </div>
            ) : (
              <Text variant="caption" tone="subtle">
                还没有扫描结果。点右上角「扫描工程」。
              </Text>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="操作记录" description="扫描与同步的逐条反馈" />
          <CardBody>
            <LogPanel lines={log} onClear={() => setLog([])} />
          </CardBody>
        </Card>
      </div>
    </Page>
  )
}

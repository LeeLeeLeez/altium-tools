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
import type { EntryApply, EntryScan, EntrySheet, PageProps } from '../types'

function keyOf(path: string, sym: string, entry: string) {
  return `${path}||${sym}||${entry}`
}

function SheetNode({
  sheet,
  childrenMap,
  selected,
  toggle,
  toggleSymbol,
  visited,
  root,
}: {
  sheet: EntrySheet
  childrenMap: Map<string, EntrySheet[]>
  selected: Set<string>
  toggle: (k: string) => void
  toggleSymbol: (s: EntrySheet, sym: string, on: boolean) => void
  visited: Set<string>
  root?: boolean
}) {
  const kids = (childrenMap.get(sheet.file_name) || [])
    .filter((k) => !visited.has(k.file_name))
  const next = new Set(visited)
  next.add(sheet.file_name)

  return (
    <div className="ew-row">
      <div className={`ew-card${root ? ' ew-card--root' : ''}`}>
        <div className="ew-title">{sheet.file_name}</div>
        {sheet.symbols.map((sym) => {
          const keys = sym.entries.map((e) => keyOf(sheet.file_path, sym.sheet_name, e.name))
          const all = keys.length > 0 && keys.every((k) => selected.has(k))
          return (
            <div className="ew-sym" key={sym.sheet_name}>
              <label className="ew-sym-name">
                <input
                  type="checkbox"
                  checked={all}
                  onChange={(e) => toggleSymbol(sheet, sym.sheet_name, e.target.checked)}
                />{' '}
                {sym.sheet_name}
                <span className="ew-file">{sym.file_name}</span>
              </label>
              <div className="ew-entries">
                {sym.entries.map((en) => {
                  const k = keyOf(sheet.file_path, sym.sheet_name, en.name)
                  return (
                    <label className="ew-entry" key={k}>
                      <input
                        type="checkbox"
                        checked={selected.has(k)}
                        onChange={() => toggle(k)}
                      />
                      {en.name}
                    </label>
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>

      {kids.length > 0 && (
        <div className="ew-children">
          {kids.map((k) => (
            <div className="ew-child" key={k.file_path}>
              <SheetNode
                sheet={k}
                childrenMap={childrenMap}
                selected={selected}
                toggle={toggle}
                toggleSymbol={toggleSymbol}
                visited={next}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export default function EntryWirePage({ setStatus, setStatusError }: PageProps) {
  const [scanInfo, setScanInfo] = useState<EntryScan | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState<'' | 'scan' | 'add' | 'del'>('')
  const [log, setLog] = useState<string[]>([])

  const tree = useMemo(() => {
    const sheets = scanInfo?.sheets || []
    const childrenMap = new Map<string, EntrySheet[]>()
    for (const s of sheets) {
      for (const p of s.parents) {
        const list = childrenMap.get(p) || []
        list.push(s)
        childrenMap.set(p, list)
      }
    }
    let roots = sheets.filter((s) => s.parents.length === 0)
    if (roots.length === 0) roots = sheets.slice(0, 1)
    return { childrenMap, roots }
  }, [scanInfo])

  const toggle = (k: string) => {
    setSelected((cur) => {
      const n = new Set(cur)
      if (n.has(k)) n.delete(k)
      else n.add(k)
      return n
    })
  }

  const toggleSymbol = (sheet: EntrySheet, sym: string, on: boolean) => {
    setSelected((cur) => {
      const n = new Set(cur)
      const symbol = sheet.symbols.find((s) => s.sheet_name === sym)
      for (const e of symbol?.entries || []) {
        const k = keyOf(sheet.file_path, sym, e.name)
        if (on) n.add(k)
        else n.delete(k)
      }
      return n
    })
  }

  const onScan = async () => {
    setBusy('scan')
    setStatus('正在扫描 sheet symbol 与 entry …')
    try {
      const r = await api.post<EntryScan>('/api/schwire/scan')
      setScanInfo(r)
      setSelected(new Set())
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(`扫描完成：${r.sheets.length} 个 SchDoc`)
      toast.success('扫描完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 扫描失败：${msg}`])
      setStatusError(msg)
      toast.danger(`扫描失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const doApply = async (action: 'add' | 'del') => {
    if (!scanInfo || selected.size === 0) return
    const label = action === 'add' ? '批量添加线 + NetLabel' : '批量删除线 + NetLabel'
    const ok = await confirm({
      title: label,
      description: `将对选中的 ${selected.size} 个 entry 执行「${label}」，是否继续？`,
      confirmText: action === 'add' ? '添加' : '删除',
    })
    if (!ok) return

    const items: { sheet_path: string; sheet_name: string; entry: string }[] = []
    for (const s of scanInfo.sheets) {
      for (const sym of s.symbols) {
        for (const en of sym.entries) {
          if (selected.has(keyOf(s.file_path, sym.sheet_name, en.name))) {
            items.push({ sheet_path: s.file_path, sheet_name: sym.sheet_name, entry: en.name })
          }
        }
      }
    }

    setBusy(action === 'add' ? 'add' : 'del')
    setStatus(`正在${action === 'add' ? '添加' : '删除'} …`)
    try {
      const r = await api.post<EntryApply>('/api/schwire/apply', { action, items })
      setLog((l) => [...l, ...(r.lines || [])])
      setStatus(
        action === 'add'
          ? `完成：线 +${r.added_wires}，标签 +${r.added_labels}`
          : `完成：线 -${r.deleted_wires}，标签 -${r.deleted_labels}`,
      )
      toast.success(action === 'add' ? '添加完成' : '删除完成')
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 失败：${msg}`])
      setStatusError(msg)
      toast.danger(`失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  return (
    <Page size="full">
      <PageHeader
        title="entry 批量连线"
        description="扫描工程里每个 sheet symbol 及其 entry；勾选 entry 后，在 symbol 外侧批量添加/删除 wire 与同名 net label。"
      />

      <div className="pg-col">
        <Card>
          <CardHeader
            title="symbol / entry 结构"
            description="勾选 symbol 会选中它下面全部 entry"
            actions={
              <div className="btn-row">
                <Button size="sm" variant="soft" onClick={onScan} loading={busy === 'scan'} disabled={!!busy}>
                  扫描
                </Button>
                <Button
                  size="sm"
                  variant="accent"
                  disabled={!!busy || selected.size === 0}
                  onClick={() => doApply('add')}
                  loading={busy === 'add'}
                >
                  添加线 + NetLabel
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  disabled={!!busy || selected.size === 0}
                  onClick={() => doApply('del')}
                  loading={busy === 'del'}
                >
                  删除线 + NetLabel
                </Button>
              </div>
            }
          />
          <CardBody>
            {scanInfo && tree.roots.length > 0 ? (
              <>
                <Text variant="caption" tone="subtle">
                  已选 {selected.size} 个 entry
                </Text>
                <div className="stack-gap" />
                <div className="sch-canvas">
                  {tree.roots.map((r) => (
                    <SheetNode
                      key={r.file_path}
                      sheet={r}
                      childrenMap={tree.childrenMap}
                      selected={selected}
                      toggle={toggle}
                      toggleSymbol={toggleSymbol}
                      visited={new Set()}
                      root
                    />
                  ))}
                </div>
              </>
            ) : (
              <Text variant="caption" tone="subtle">
                还没有扫描结果。点右上角「扫描」。
              </Text>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="操作记录" description="扫描 / 添加 / 删除的逐条反馈" />
          <CardBody>
            <LogPanel lines={log} onClear={() => setLog([])} />
          </CardBody>
        </Card>
      </div>
    </Page>
  )
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Grid,
  Input,
  Page,
  PageHeader,
  Select,
  Stat,
  Switch,
  Table,
  Text,
  confirm,
  toast,
} from 'oink-ui'
import type { TableColumn } from 'oink-ui'

import { api, errText } from '../api'
import LayerStrip from '../components/LayerStrip'
import LogPanel from '../components/LogPanel'
import type { PageProps, StripItem } from '../types'

interface JsonDirItem {
  name: string
  path: string
  totalLayers: number
  Lp: number
  Ls: number
  Lgnd: number
  total_mm: number
  cu_mm: number
  diel_mm: number
  interfaces: number
  cuMode: string
  topToBottom: string
  counts: Record<string, number>
}

interface ParsedStack {
  name: string
  path: string
  totalLayers: number
  rect: string
  cuMode: string
  Lp: number
  Ls: number
  Lgnd: number
  dPP_um: number
  dSS_um: number
  dPS_um: number
  counts: Record<string, number>
  topToBottom: string
  thickness: {
    total_mm: number
    cu_mm: number
    diel_mm: number
    calc_total_mm: number
    interfaces: number
  }
  strip: StripItem[]
}

interface PrimCounts {
  polygon: number
  cutout: number
  region: number
  fill: number
  arc: number
  track: number
  total: number
}

interface PlanRow {
  order: number
  targetName: string
  type: string
  label: string
  color: string
  cu_oz: number
  cu_um: number
  cu_mil: number
  gapAfter_um: number | null
  gapAfter_mil: number | null
  gapDielType: string | null
  srcOrder: number | null
  srcName: string
  srcInternal: string
  srcLabel: string
  srcCounts: PrimCounts
  matchReason: string
  action: 'keep' | 'redraw' | 'new_draw' | 'empty'
  isNewLayer: boolean
}

interface SrcLayerOption {
  order: number
  pcbName: string
  internal: string
  type: string
  label: string
  counts: PrimCounts
}

interface PreviewRes {
  ok: boolean
  srcBoard: {
    fileName: string
    filePath: string
    layerCount: number
    totalThicknessMm: number | null
    modified: boolean
    coreDefault: { material: string; constant: number }
    prepregDefault: { material: string; constant: number }
  }
  srcStack: ParsedStack
  tgtStack: ParsedStack
  validation: {
    ok: boolean
    errors: string[]
    warnings: string[]
  }
  srcLayerOptions: SrcLayerOption[]
  planRows: PlanRow[]
  summary: {
    keep: number
    redraw: number
    newDraw: number
    empty: number
    deltaLayers: number
  }
  buriedVias: {
    totalVias: number
    buriedCount: number
    fullInnerBuriedCount: number
    spans: { lowLayer: string; highLayer: string; count: number }[]
    firstInner: string
    lastInner: string
    willAdjust: boolean
    newLastInner: string
  }
  defaultOutPath: string
  outPath: string
}

interface ExecuteRes {
  ok: boolean
  srcPcbPath: string
  outPcbPath: string
  elapsedSec: number
  keptLayers: number
  drawnLayers: number
  totalDeleted: number
  totalCreated: Record<string, number>
  totalFailed: number
  saved: boolean
  verification: {
    layerCount: number
    totalThicknessMm: number
    polygonCount: number
    unpouredPolygons: number
    fillCount: number
    viaCount: number
  }
  log: string[]
}

const ACTION_BADGE: Record<
  PlanRow['action'],
  { label: string; tone: 'success' | 'accent' | 'warning' | 'neutral' }
> = {
  keep: { label: '原地保留', tone: 'success' },
  redraw: { label: '清空重绘', tone: 'accent' },
  new_draw: { label: '新增绘制', tone: 'warning' },
  empty: { label: '留空', tone: 'neutral' },
}

function fmtCounts(c: PrimCounts | undefined): string {
  if (!c || c.total === 0) return '空'
  const parts: string[] = []
  if (c.polygon) parts.push(`铺铜 ${c.polygon}`)
  if (c.fill) parts.push(`Fill ${c.fill}`)
  if (c.arc) parts.push(`Arc ${c.arc}`)
  if (c.cutout) parts.push(`Cutout ${c.cutout}`)
  if (c.track) parts.push(`Track ${c.track}`)
  if (c.region) parts.push(`Region ${c.region}`)
  return parts.join(' / ')
}

export default function StackupTransformPage({
  setStatus,
  setStatusError,
}: PageProps) {
  const [jsonDir, setJsonDir] = useState('')
  const [jsonFiles, setJsonFiles] = useState<JsonDirItem[]>([])

  const [srcJsonPath, setSrcJsonPath] = useState('')
  const [tgtJsonPath, setTgtJsonPath] = useState('')
  const [tgtMode, setTgtMode] = useState<'file' | 'paste'>('file')
  const [tgtPasteText, setTgtPasteText] = useState('')

  const [srcParsed, setSrcParsed] = useState<ParsedStack | null>(null)
  const [tgtParsed, setTgtParsed] = useState<ParsedStack | null>(null)

  const [outPath, setOutPath] = useState('')
  const [outPathEdited, setOutPathEdited] = useState(false)
  const [adjustBuriedVias, setAdjustBuriedVias] = useState(true)
  const [repour, setRepour] = useState(true)
  const [overwrite, setOverwrite] = useState(true)
  const [forceRedrawAll, setForceRedrawAll] = useState(false)

  const [customMapping, setCustomMapping] = useState<Record<string, string>>({})
  const [preview, setPreview] = useState<PreviewRes | null>(null)
  const [execRes, setExecRes] = useState<ExecuteRes | null>(null)
  const [busy, setBusy] = useState<'' | 'dir' | 'preview' | 'execute'>('')
  const [log, setLog] = useState<string[]>([])

  const loadJsonDir = useCallback(
    async (dirOverride?: string) => {
      setBusy('dir')
      try {
        const q = dirOverride !== undefined ? `?dir=${encodeURIComponent(dirOverride)}` : ''
        const r = await api.get<{
          ok: boolean
          dir: string
          exists: boolean
          files: JsonDirItem[]
        }>(`/api/stackup-transform/jsons${q}`)
        setJsonDir(r.dir || '')
        setJsonFiles(r.files || [])
        return r
      } catch (e) {
        setStatusError(errText(e))
        return null
      } finally {
        setBusy('')
      }
    },
    [setStatusError],
  )

  const parseOne = useCallback(
    async (which: 'src' | 'tgt', path: string, data?: string) => {
      try {
        const body = data !== undefined ? { data } : { path }
        const r = await api.post<{ ok: boolean; stack: ParsedStack }>(
          '/api/stackup-transform/parse',
          body,
        )
        if (which === 'src') setSrcParsed(r.stack)
        else setTgtParsed(r.stack)
      } catch (e) {
        if (which === 'src') setSrcParsed(null)
        else setTgtParsed(null)
        setStatusError(`解析${which === 'src' ? '源' : '目标'} JSON 失败：${errText(e)}`)
      }
    },
    [setStatusError],
  )

  // 初始化加载上次保存的目录与选择
  useEffect(() => {
    ;(async () => {
      const [dirRes, cfgRes] = await Promise.all([
        loadJsonDir(),
        api.get<{ config: Record<string, unknown> }>('/api/config').catch(() => ({ config: {} })),
      ])
      const cfg = (cfgRes?.config || {}) as Record<string, unknown>
      const files = dirRes?.files || []
      const savedSrc = String(cfg.stk_xform_src_json || '')
      const savedTgt = String(cfg.stk_xform_tgt_json || '')
      const defaultSrc =
        savedSrc ||
        files.find((f) => f.name.includes('18层不完全交错'))?.path ||
        files[0]?.path ||
        ''
      const defaultTgt =
        savedTgt ||
        files.find((f) => f.path !== defaultSrc)?.path ||
        files[0]?.path ||
        ''
      if (defaultSrc) {
        setSrcJsonPath(defaultSrc)
        parseOne('src', defaultSrc)
      }
      if (defaultTgt) {
        setTgtJsonPath(defaultTgt)
        parseOne('tgt', defaultTgt)
      }
    })()
  }, [loadJsonDir, parseOne])

  const onBrowseDir = async () => {
    try {
      const r = await api.post<{ path: string; canceled: boolean }>(
        '/api/dialog/folder',
        { title: '选择叠层 JSON 目录', dir: jsonDir },
      )
      if (!r.canceled && r.path) {
        await loadJsonDir(r.path)
        setStatus(`已切换叠层 JSON 目录：${r.path}`)
      }
    } catch (e) {
      setStatusError(errText(e))
    }
  }

  const onBrowseFile = async (which: 'src' | 'tgt') => {
    try {
      const r = await api.post<{ path: string; canceled: boolean }>(
        '/api/dialog/file',
        {
          kind: 'json',
          title: which === 'src' ? '选择源 PCB 对应的叠层 JSON' : '选择目标叠层 JSON',
          dir: jsonDir,
        },
      )
      if (!r.canceled && r.path) {
        if (which === 'src') {
          setSrcJsonPath(r.path)
          parseOne('src', r.path)
        } else {
          setTgtMode('file')
          setTgtJsonPath(r.path)
          setOutPathEdited(false)
          parseOne('tgt', r.path)
        }
        setPreview(null)
        setCustomMapping({})
      }
    } catch (e) {
      setStatusError(errText(e))
    }
  }

  const buildPayload = (mappingOverride?: Record<string, string>) => {
    const payload: Record<string, unknown> = {
      srcJsonPath,
      outPath: outPathEdited ? outPath : '',
      customMapping: mappingOverride ?? customMapping,
      forceRedrawAll,
    }
    if (tgtMode === 'paste') {
      payload.tgtJsonData = tgtPasteText
    } else {
      payload.tgtJsonPath = tgtJsonPath
    }
    return payload
  }

  const runPreview = async (mappingOverride?: Record<string, string>) => {
    if (!srcJsonPath) {
      toast.warning('请先选择源 PCB 对应的叠层 JSON')
      return
    }
    if (tgtMode === 'file' && !tgtJsonPath) {
      toast.warning('请先选择目标叠层 JSON')
      return
    }
    if (tgtMode === 'paste' && !tgtPasteText.trim()) {
      toast.warning('请先粘贴目标叠层 JSON 内容')
      return
    }

    setBusy('preview')
    setStatus('正在读取当前 PCB 叠层与铜皮元素，生成改造方案 …')
    try {
      const r = await api.post<PreviewRes>(
        '/api/stackup-transform/preview',
        buildPayload(mappingOverride),
      )
      setPreview(r)
      setSrcParsed(r.srcStack)
      setTgtParsed(r.tgtStack)
      if (!outPathEdited) {
        setOutPath(r.defaultOutPath)
      }
      const msg = r.validation.ok
        ? `方案就绪：${r.srcBoard.fileName}（${r.srcBoard.layerCount}层）→ ${r.tgtStack.totalLayers}层（保留 ${r.summary.keep} / 重绘 ${r.summary.redraw} / 新增 ${r.summary.newDraw}）`
        : `方案存在校验错误：${r.validation.errors[0]}`
      setLog((l) => [
        ...l,
        `📋 预览完成：${msg}`,
        ...(r.validation.warnings || []).map((w) => `   ⚠ ${w}`),
        ...(r.validation.errors || []).map((e) => `   ❌ ${e}`),
      ])
      if (r.validation.ok) {
        setStatus(msg)
        toast.success('改造方案已生成，请核对下方逐层映射表')
      } else {
        setStatusError(msg)
        toast.danger(r.validation.errors[0] || '校验未通过')
      }
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 预览失败：${msg}`])
      setStatusError(msg)
      toast.danger(`预览失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const onOverrideLayer = async (order: number, newSrcInternal: string) => {
    const next = { ...customMapping, [String(order)]: newSrcInternal }
    setCustomMapping(next)
    await runPreview(next)
  }

  const onExecute = async () => {
    if (!preview || !preview.validation.ok) {
      toast.warning('请先点击「扫描 / 生成改造方案」并确认校验通过')
      return
    }
    const targetOut = (outPath || preview.defaultOutPath).trim()
    const ok = await confirm({
      title: '确认执行叠层结构改造',
      description:
        `源 PCB：${preview.srcBoard.fileName}（保持原文件不动）\n` +
        `复制件输出：${targetOut}\n` +
        `叠层变化：${preview.srcBoard.layerCount} 层 → ${preview.tgtStack.totalLayers} 层` +
        `（原地保留 ${preview.summary.keep} 层，清空重绘 ${preview.summary.redraw} 层，新增绘制 ${preview.summary.newDraw} 层）\n` +
        (preview.buriedVias.willAdjust && adjustBuriedVias
          ? `盲埋孔调整：${preview.buriedVias.fullInnerBuriedCount} 个跨内层盲埋孔将自动调整至 ${preview.buriedVias.newLastInner}\n`
          : '') +
        '\n软件将自动拷贝副本、在 AD 中打开副本、修改叠层并绘制各层绕组，整个过程约需 15~60 秒。是否继续？',
      confirmText: '开始生成新 PCB',
    })
    if (!ok) return

    setBusy('execute')
    setExecRes(null)
    setStatus('正在自动拷贝 PCB、修改叠层并重绘元素（请勿手动切换 AD 文档）…')
    try {
      const payload = {
        ...buildPayload(),
        outPath: targetOut,
        adjustBuriedVias,
        repour,
        overwrite,
      }
      const r = await api.post<ExecuteRes>('/api/stackup-transform/execute', payload)
      setExecRes(r)
      setLog((l) => [...l, ...(r.log || [])])
      const msg = `改造成功（${r.elapsedSec}s）：已生成 ${r.verification.layerCount} 层 PCB → ${r.outPcbPath}`
      setStatus(msg)
      toast.success(msg)
    } catch (e) {
      const msg = errText(e)
      setLog((l) => [...l, `❌ 执行失败：${msg}`])
      setStatusError(msg)
      toast.danger(`执行失败：${msg}`)
    } finally {
      setBusy('')
    }
  }

  const fileOptions = useMemo(
    () =>
      jsonFiles.map((f) => ({
        value: f.path,
        label: `${f.name}  （${f.totalLayers}层 · ${f.total_mm}mm · P${f.counts.P}/A${f.counts.A}/B${f.counts.B}/G${f.counts.G} · ${f.interfaces}界面）`,
      })),
    [jsonFiles],
  )

  const srcLayerSelectOptions = useMemo(() => {
    const opts = (preview?.srcLayerOptions || []).map((s) => ({
      value: s.internal,
      label: `#${s.order} ${s.pcbName} (${s.label || s.type}) [${s.counts.total}件]`,
    }))
    opts.push({ value: '__EMPTY__', label: '（留空，不绘制铜皮）' })
    return opts
  }, [preview])

  const columns: TableColumn<PlanRow>[] = [
    {
      key: 'order',
      header: '#',
      width: '44px',
      align: 'center',
      render: (r) => <span>{r.order}</span>,
    },
    {
      key: 'targetName',
      header: '目标层',
      width: '150px',
      render: (r) => (
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <span
            style={{
              width: 10,
              height: 10,
              borderRadius: 3,
              background: r.color,
              display: 'inline-block',
              flexShrink: 0,
            }}
          />
          <strong style={{ fontFamily: 'monospace' }}>{r.targetName}</strong>
          <Text variant="caption" tone="subtle">
            {r.label}
          </Text>
        </div>
      ),
    },
    {
      key: 'cu',
      header: '目标铜厚',
      width: '115px',
      render: (r) => (
        <span>
          {r.cu_oz} oz ({r.cu_um} µm)
        </span>
      ),
    },
    {
      key: 'gap',
      header: '下方介质',
      width: '125px',
      render: (r) =>
        r.gapAfter_um == null ? (
          <Text variant="caption" tone="subtle">
            —（底层）
          </Text>
        ) : (
          <span>
            {r.gapAfter_um} µm{' '}
            <span style={{ opacity: 0.65 }}>
              {r.gapDielType === 'core' ? 'Core' : 'PP'}
            </span>
          </span>
        ),
    },
    {
      key: 'src',
      header: '复制来源层（可覆写）',
      width: '240px',
      render: (r) => (
        <Select
          size="sm"
          value={r.srcInternal}
          options={srcLayerSelectOptions}
          disabled={busy !== ''}
          onChange={(v) => onOverrideLayer(r.order, v)}
        />
      ),
    },
    {
      key: 'counts',
      header: '来源图元',
      width: '175px',
      render: (r) => <Text variant="caption">{fmtCounts(r.srcCounts)}</Text>,
    },
    {
      key: 'action',
      header: '操作',
      width: '92px',
      align: 'center',
      render: (r) => {
        const b = ACTION_BADGE[r.action]
        return (
          <Badge tone={b.tone} variant="soft">
            {b.label}
          </Badge>
        )
      },
    },
    {
      key: 'reason',
      header: '匹配依据',
      render: (r) => (
        <Text variant="caption" tone="subtle">
          {r.matchReason}
        </Text>
      ),
    },
  ]

  return (
    <Page size="full">
      <PageHeader
        title="叠层结构改造"
        description="基于源/目标叠层 JSON，自动拷贝当前打开的源 PCB，在复制件上重构层叠（层数/层名/铜厚/介质）并绘制对应绕组元素，一键生成新叠层 PCB。"
        actions={
          <>
            <Button
              variant="soft"
              loading={busy === 'preview'}
              disabled={busy === 'execute'}
              onClick={() => runPreview()}
            >
              扫描 / 生成改造方案
            </Button>
            <Button
              variant="accent"
              loading={busy === 'execute'}
              disabled={!preview || !preview.validation.ok || busy !== ''}
              onClick={onExecute}
            >
              执行自动生成副本 PCB
            </Button>
          </>
        }
      />

      {/* 1. 叠层 JSON 选择区 */}
      <Card>
        <CardHeader
          title="1. 选择源叠层 JSON 与目标叠层 JSON"
          actions={
            <div style={{ display: 'flex', gap: 8 }}>
              <Button size="sm" variant="soft" onClick={onBrowseDir} disabled={busy !== ''}>
                浏览 JSON 目录…
              </Button>
              <Button
                size="sm"
                variant="ghost"
                loading={busy === 'dir'}
                onClick={() => loadJsonDir(jsonDir)}
              >
                刷新列表
              </Button>
            </div>
          }
        />
        <CardBody>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <Field label="叠层 JSON 目录（自动扫描 matrix-transformer-stackup 格式 JSON）">
              <div style={{ display: 'flex', gap: 8 }}>
                <Input
                  value={jsonDir}
                  onChange={(v) => setJsonDir(v)}
                  placeholder="例如：E:\project\800-6\AI_train\calcu_html\json"
                />
                <Button
                  size="sm"
                  variant="soft"
                  onClick={() => loadJsonDir(jsonDir)}
                  disabled={busy !== ''}
                >
                  加载
                </Button>
              </div>
            </Field>

            <Grid columns={2} gap={4}>
              {/* 源叠层 JSON */}
              <div
                style={{
                  border: '1px solid var(--oink-border, rgba(128,128,128,0.22))',
                  borderRadius: 10,
                  padding: 12,
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <strong>源 PCB 对应的叠层 JSON</strong>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => onBrowseFile('src')}
                    disabled={busy !== ''}
                  >
                    选择文件…
                  </Button>
                </div>

                {fileOptions.length > 0 && (
                  <Select
                    value={fileOptions.some((o) => o.value === srcJsonPath) ? srcJsonPath : ''}
                    options={fileOptions}
                    placeholder="从目录列表快速选择源叠层 JSON"
                    onChange={(v) => {
                      setSrcJsonPath(v)
                      setPreview(null)
                      setCustomMapping({})
                      parseOne('src', v)
                    }}
                  />
                )}

                <Input
                  size="sm"
                  value={srcJsonPath}
                  onChange={(v) => {
                    setSrcJsonPath(v)
                    setPreview(null)
                  }}
                  onBlur={() => {
                    if (srcJsonPath) parseOne('src', srcJsonPath)
                  }}
                  placeholder="源叠层 JSON 完整路径"
                />

                {srcParsed && (
                  <>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                      <Badge tone="neutral" variant="soft">
                        {srcParsed.totalLayers} 层
                      </Badge>
                      <Badge tone="neutral" variant="soft">
                        板厚 {srcParsed.thickness.total_mm} mm（铜 {srcParsed.thickness.cu_mm} / 介质{' '}
                        {srcParsed.thickness.diel_mm}）
                      </Badge>
                      <Badge tone="neutral" variant="soft">
                        P{srcParsed.counts.P} / A{srcParsed.counts.A} / B{srcParsed.counts.B} / G
                        {srcParsed.counts.G}
                      </Badge>
                      <Badge tone="neutral" variant="soft">
                        {srcParsed.thickness.interfaces} 原副边界面
                      </Badge>
                    </div>
                    <LayerStrip strip={srcParsed.strip} />
                  </>
                )}
              </div>

              {/* 目标叠层 JSON */}
              <div
                style={{
                  border: '1px solid var(--oink-border, rgba(128,128,128,0.22))',
                  borderRadius: 10,
                  padding: 12,
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <strong>目标叠层 JSON（想要生成的叠层）</strong>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <Button
                      size="sm"
                      variant={tgtMode === 'file' ? 'soft' : 'ghost'}
                      onClick={() => setTgtMode('file')}
                    >
                      文件选择
                    </Button>
                    <Button
                      size="sm"
                      variant={tgtMode === 'paste' ? 'soft' : 'ghost'}
                      onClick={() => setTgtMode('paste')}
                    >
                      粘贴 JSON
                    </Button>
                    {tgtMode === 'file' && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => onBrowseFile('tgt')}
                        disabled={busy !== ''}
                      >
                        选择文件…
                      </Button>
                    )}
                  </div>
                </div>

                {tgtMode === 'file' ? (
                  <>
                    {fileOptions.length > 0 && (
                      <Select
                        value={fileOptions.some((o) => o.value === tgtJsonPath) ? tgtJsonPath : ''}
                        options={fileOptions}
                        placeholder="从目录列表快速选择目标叠层 JSON"
                        onChange={(v) => {
                          setTgtJsonPath(v)
                          setOutPathEdited(false)
                          setPreview(null)
                          setCustomMapping({})
                          parseOne('tgt', v)
                        }}
                      />
                    )}
                    <Input
                      size="sm"
                      value={tgtJsonPath}
                      onChange={(v) => {
                        setTgtJsonPath(v)
                        setOutPathEdited(false)
                        setPreview(null)
                      }}
                      onBlur={() => {
                        if (tgtJsonPath) parseOne('tgt', tgtJsonPath)
                      }}
                      placeholder="目标叠层 JSON 完整路径"
                    />
                  </>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <textarea
                      rows={4}
                      value={tgtPasteText}
                      onChange={(e) => {
                        setTgtPasteText(e.target.value)
                        setPreview(null)
                      }}
                      placeholder="直接粘贴目标叠层的完整 JSON 内容 …"
                      style={{
                        width: '100%',
                        fontFamily: 'monospace',
                        fontSize: 12,
                        padding: 8,
                        borderRadius: 6,
                        border: '1px solid var(--oink-border, rgba(128,128,128,0.3))',
                        background: 'transparent',
                        color: 'inherit',
                      }}
                    />
                    <Button
                      size="sm"
                      variant="soft"
                      onClick={() => parseOne('tgt', '', tgtPasteText)}
                    >
                      解析粘贴的 JSON
                    </Button>
                  </div>
                )}

                {tgtParsed && (
                  <>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                      <Badge tone="accent" variant="soft">
                        {tgtParsed.totalLayers} 层
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        板厚 {tgtParsed.thickness.total_mm} mm（铜 {tgtParsed.thickness.cu_mm} / 介质{' '}
                        {tgtParsed.thickness.diel_mm}）
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        P{tgtParsed.counts.P} / A{tgtParsed.counts.A} / B{tgtParsed.counts.B} / G
                        {tgtParsed.counts.G}
                      </Badge>
                      <Badge tone="accent" variant="soft">
                        {tgtParsed.thickness.interfaces} 原副边界面
                      </Badge>
                    </div>
                    <LayerStrip strip={tgtParsed.strip} />
                  </>
                )}
              </div>
            </Grid>
          </div>
        </CardBody>
      </Card>

      {/* 2. 复制件输出路径与选项 */}
      <Card>
        <CardHeader title="2. 输出复制件与执行选项" />
        <CardBody>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <Field label="新生成的复制件 PCB 路径（自动基于源 PCB 同目录命名，绝不修改源 PCB）">
              <Input
                value={outPath}
                onChange={(v) => {
                  setOutPath(v)
                  setOutPathEdited(true)
                }}
                placeholder="点击「扫描 / 生成改造方案」后自动填充默认路径，也可手动修改"
              />
            </Field>
            <Grid columns={4} gap={3}>
              <Field label="自动调整跨内层盲埋孔" hint="如 MidLayer1..16 → MidLayer1..18">
                <Switch checked={adjustBuriedVias} onChange={setAdjustBuriedVias} />
              </Field>
              <Field label="完成后重铺多边形" hint="确保所有铺铜与挖空自动避让">
                <Switch checked={repour} onChange={setRepour} />
              </Field>
              <Field label="允许覆盖同名复制件" hint="开启时原文件自动备份为 .bak">
                <Switch checked={overwrite} onChange={setOverwrite} />
              </Field>
              <Field label="强制全层重绘" hint="关闭 = 几何一致的层原地保留">
                <Switch
                  checked={forceRedrawAll}
                  onChange={(v) => {
                    setForceRedrawAll(v)
                    setPreview(null)
                  }}
                />
              </Field>
            </Grid>
          </div>
        </CardBody>
      </Card>

      {/* 3. 预览方案 */}
      {preview && (
        <Card>
          <CardHeader
            title={`3. 改造方案预览 —— ${preview.srcBoard.fileName}`}
            actions={
              <Badge tone={preview.validation.ok ? 'success' : 'danger'} variant="soft">
                {preview.validation.ok ? '校验通过 · 可执行' : '校验未通过'}
              </Badge>
            }
          />
          <CardBody>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              {preview.validation.errors.length > 0 && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 8,
                    background: 'rgba(239, 68, 68, 0.12)',
                    border: '1px solid rgba(239, 68, 68, 0.35)',
                  }}
                >
                  {preview.validation.errors.map((e, i) => (
                    <div key={i}>❌ {e}</div>
                  ))}
                </div>
              )}

              {preview.validation.warnings.length > 0 && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 8,
                    background: 'rgba(245, 158, 11, 0.12)',
                    border: '1px solid rgba(245, 158, 11, 0.35)',
                  }}
                >
                  {preview.validation.warnings.map((w, i) => (
                    <div key={i}>⚠ {w}</div>
                  ))}
                </div>
              )}

              <Grid columns={4} gap={3}>
                <Stat
                  label="层数变化"
                  value={`${preview.srcBoard.layerCount} → ${preview.tgtStack.totalLayers} 层`}
                  hint={
                    preview.summary.deltaLayers === 0
                      ? '层数相同，重排叠层与铜厚'
                      : preview.summary.deltaLayers > 0
                        ? `新增 ${preview.summary.deltaLayers} 个铜层`
                        : `减少 ${-preview.summary.deltaLayers} 个铜层`
                  }
                />
                <Stat
                  label="目标设计厚度"
                  value={`${preview.tgtStack.thickness.total_mm} mm`}
                  hint={`铜 ${preview.tgtStack.thickness.cu_mm} / 介质 ${preview.tgtStack.thickness.diel_mm} mm`}
                />
                <Stat
                  label="层绘制计划"
                  value={`留 ${preview.summary.keep} / 绘 ${preview.summary.redraw + preview.summary.newDraw}`}
                  hint={`清空重绘 ${preview.summary.redraw} · 新增绘制 ${preview.summary.newDraw}`}
                />
                <Stat
                  label="过孔 / 盲埋孔"
                  value={`${preview.buriedVias.totalVias} / ${preview.buriedVias.buriedCount}`}
                  hint={
                    preview.buriedVias.willAdjust
                      ? `${preview.buriedVias.fullInnerBuriedCount} 个将调整至 ${preview.buriedVias.newLastInner}`
                      : '无需调整盲埋孔跨度'
                  }
                />
              </Grid>

              <Table
                columns={columns}
                data={preview.planRows}
                rowKey={(r) => String(r.order)}
              />
            </div>
          </CardBody>
        </Card>
      )}

      {/* 4. 复核结果 */}
      {execRes && (
        <Card>
          <CardHeader
            title="4. 生成结果复核"
            actions={
              <Badge tone={execRes.totalFailed === 0 ? 'success' : 'warning'} variant="soft">
                耗时 {execRes.elapsedSec}s · {execRes.saved ? '已保存' : '未保存'}
              </Badge>
            }
          />
          <CardBody>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <Grid columns={4} gap={3}>
                <Stat label="目标层数" value={`${execRes.verification.layerCount} 层`} />
                <Stat
                  label="实测总板厚（含阻焊）"
                  value={`${execRes.verification.totalThicknessMm} mm`}
                />
                <Stat
                  label="多边形总数"
                  value={`${execRes.verification.polygonCount}`}
                  hint={`未铺铜 ${execRes.verification.unpouredPolygons} 个`}
                />
                <Stat
                  label="保留 / 重绘层"
                  value={`${execRes.keptLayers} / ${execRes.drawnLayers}`}
                  hint={execRes.totalFailed ? `失败项 ${execRes.totalFailed}` : '零失败'}
                />
              </Grid>
              <Text variant="caption">
                输出文件：<code>{execRes.outPcbPath}</code>（已在 Altium Designer 中打开）
              </Text>
            </div>
          </CardBody>
        </Card>
      )}

      {/* 日志 */}
      <Card>
        <CardHeader
          title="操作日志"
          description="选好源/目标叠层 JSON 后，先点右上角「扫描 / 生成改造方案」预览逐层映射。"
        />
        <CardBody>
          <LogPanel lines={log} onClear={() => setLog([])} />
        </CardBody>
      </Card>
    </Page>
  )
}

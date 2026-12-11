import { useCallback, useEffect, useState } from 'react'
import {
  AppShell,
  Badge,
  Button,
  Confirmer,
  Icon,
  Nav,
  NavGroup,
  NavItem,
  OinkProvider,
  Toaster,
  useOink,
} from 'oink-ui'

import LayoutViewPage from './pages/LayoutViewPage'
import MidpointPage from './pages/MidpointPage'
import StackupPage from './pages/StackupPage'
import StackupTransformPage from './pages/StackupTransformPage'
import SwapPage from './pages/SwapPage'
import OverwritePage from './pages/OverwritePage'
import SnapshotPage from './pages/SnapshotPage'
import CoreSlotPage from './pages/CoreSlotPage'
import PourCutPage from './pages/PourCutPage'
import WindingPage from './pages/WindingPage'
import QCSwapPage from './pages/QCSwapPage'
import NetClassPage from './pages/NetClassPage'
import SymPourPage from './pages/SymPourPage'
import DedupPage from './pages/DedupPage'
import PortSyncPage from './pages/PortSyncPage'
import EntryWirePage from './pages/EntryWirePage'
import WindingConvertPage from './pages/WindingConvertPage'
import { api, errText } from './api'

type IconName = React.ComponentProps<typeof Icon>['name']

interface NavDef {
  group: string
  items: { id: string; text: string; icon: IconName }[]
}

const NAV: NavDef[] = [
  {
    group: '工程管理',
    items: [{ id: 'snapshot', text: '工程快照', icon: 'archive' }],
  },
  {
    group: '原理图操作',
    items: [
      { id: 'portsync', text: 'port 父子图同步', icon: 'file' },
      { id: 'entrywire', text: 'entry 批量连线', icon: 'grid' },
    ],
  },
  {
    group: 'PCB 操作',
    items: [
      { id: 'layoutview', text: '布局视图', icon: 'layout' },
      { id: 'midpoint', text: '画中点短线', icon: 'grid' },
      { id: 'stackup', text: '叠层设计', icon: 'layout' },
      { id: 'stackuptransform', text: '叠层结构改造', icon: 'shuffle' },
      { id: 'swap', text: '层交换', icon: 'shuffle' },
      { id: 'overwrite', text: '叠层覆盖', icon: 'copy' },
      { id: 'coreslot', text: '磁芯挖槽', icon: 'archive' },
      { id: 'pourcut', text: '铺铜挖空', icon: 'layout' },
      { id: 'winding', text: '绕组矩阵绘制', icon: 'grid' },
      { id: 'qcswap', text: 'QC 块交换', icon: 'shuffle' },
      { id: 'netclass', text: '原副边 NetClass', icon: 'grid' },
      { id: 'sympour', text: '铺铜对称调整', icon: 'shuffle' },
      { id: 'dedup', text: '元素去重', icon: 'copy' },
      { id: 'windingconvert', text: 'pcb_winding流程化转换', icon: 'layout' },
    ],
  },
]

export default function App() {
  return (
    <OinkProvider
      defaultTheme="system"
      defaultAccent="blue"
      locale="zh-CN"
      storageKey="altium-tools"
    >
      <Shell />
      <Toaster />
      <Confirmer />
    </OinkProvider>
  )
}

const BUILD_TAG = '2.0.2 / 2026-12-11'

interface BridgeStatus {
  connected: boolean
  altium_running?: boolean
  agent_running?: boolean
  launched?: boolean
  message?: string
  error?: string | null
  /** eda-agent 是否已指定；false 时顶栏出现「指定 eda-agent」按钮 */
  mcp_ready?: boolean
  hint?: string
  exe?: string
  exe_source?: string
  agent_version?: string
  agent_too_old?: boolean
}

function Shell() {
  // 支持 ?page=stackup 这样的深链（截图/自动化/外部跳转都用得上）
  const [page, setPage] = useState(() => {
    try {
      const p = new URLSearchParams(window.location.search).get('page')
      const ok = NAV.some((g) => g.items.some((i) => i.id === p))
      return ok ? (p as string) : 'midpoint'
    } catch {
      return 'midpoint'
    }
  })
  const [status, setStatus] = useState('就绪')
  const [statusError, setStatusError] = useState(false)
  const [bridge, setBridge] = useState<BridgeStatus>({ connected: false })
  // null=还没探到；false=后端没起来（Python 缺失/依赖缺失）；true=后端在
  const [backendOk, setBackendOk] = useState<boolean | null>(null)
  const [connecting, setConnecting] = useState(false)
  const { resolvedTheme, setTheme } = useOink()

  const setStatusSafe = useCallback((msg: string) => {
    setStatus(msg)
    setStatusError(false)
  }, [])

  const setStatusErrorSafe = useCallback((msg: string) => {
    setStatus(msg)
    setStatusError(true)
  }, [])

  useEffect(() => {
    let alive = true
    const tick = () =>
      api
        .get<{ status: BridgeStatus }>('/api/bridge/status')
        .then((d) => {
          if (!alive) return
          if (d?.status) {
            setBridge(d.status)
            setBackendOk(true)
          }
        })
        .catch(() => {
          if (!alive) return
          setBackendOk(false)
          setBridge((prev) => ({ ...prev, connected: false, agent_running: false }))
        })
    tick()
    const t = window.setInterval(tick, 10000)
    return () => {
      alive = false
      window.clearInterval(t)
    }
  }, [])

  const shared = {
    setStatus: setStatusSafe,
    setStatusError: setStatusErrorSafe,
    active: page,
  }

  const missingAgent = bridge.mcp_ready === false
  const staleBackend = backendOk === true && bridge.mcp_ready === undefined
  const badgeText = bridge.connected
    ? 'AD 桥接已连接'
    : backendOk === false
      ? '后端未启动'
      : missingAgent
        ? '未指定 eda-agent'
        : staleBackend
          ? '后端版本过旧'
          : bridge.altium_running
            ? 'EDA Agent 未启动'
            : 'AD 桥接未连接'

  return (
    <AppShell collapseBelow="md">
      <AppShell.Header>
        <div className="appbar">
          <AppShell.Trigger target="sidebar" />
          <span className="appbar__title">Altium 工具集</span>
          <Badge
            tone={bridge.connected ? 'success' : backendOk === false || missingAgent || staleBackend ? 'danger' : bridge.altium_running ? 'warning' : 'neutral'}
            variant="soft"
          >
            {badgeText}
          </Badge>
          {missingAgent && (
            <Button
              size="sm"
              variant="soft"
              onClick={async () => {
                setStatusSafe('请在弹出的对话框里选中 eda-agent 仓库目录（含 .venv 的那一层）…')
                try {
                  const r = await api.post<{
                    status: BridgeStatus
                    path?: string
                    canceled?: boolean
                  }>('/api/bridge/agent/pick')
                  if (r?.status) setBridge(r.status)
                  if (r?.canceled) {
                    setStatusSafe('已取消选择 eda-agent 目录')
                  } else if (r?.status?.mcp_ready) {
                    setStatusSafe(
                      `eda-agent 已指定（v${r.status.agent_version || '?'}）：${
                        r.status.exe || r.path || ''
                      }`,
                    )
                  } else {
                    setStatusErrorSafe(
                      r?.status?.hint || '仍不可用：请确认选中的是 eda-agent 仓库目录',
                    )
                  }
                } catch (e) {
                  setStatusErrorSafe(errText(e))
                }
              }}
            >
              指定 eda-agent
            </Button>
          )}
          <Button
            size="sm"
            variant={bridge.connected ? 'soft' : 'accent'}
            loading={connecting}
            onClick={async () => {
              setConnecting(true)
              setStatusSafe('正在连接 Altium（如 EDA Agent 未启动将自动拉起）…')
              try {
                const r = await api.post<{ status: BridgeStatus }>(
                  '/api/bridge/connect',
                )
                setBridge(r.status)
                if (r.status.connected) {
                  setStatusSafe(r.status.message || '已连接 Altium')
                } else {
                  setStatusErrorSafe(
                    r.status.error || r.status.message || 'Altium / EDA Agent 未响应',
                  )
                }
              } catch (e) {
                setBridge((prev) => ({ ...prev, connected: false, agent_running: false }))
                setStatusErrorSafe(errText(e))
                api
                  .get<{ status: BridgeStatus }>('/api/bridge/status')
                  .then((d) => {
                    if (d?.status) setBridge(d.status)
                  })
                  .catch(() => {})
              } finally {
                setConnecting(false)
              }
            }}
          >
            {bridge.connected ? '重新连接' : '连接 Altium'}
          </Button>
          <span className="appbar__spacer" />
          <Button
            size="sm"
            variant="ghost"
            leading={<Icon name={resolvedTheme === 'dark' ? 'sun' : 'moon'} />}
            onClick={() => setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')}
          >
            {resolvedTheme === 'dark' ? '浅色' : '深色'}
          </Button>
        </div>
      </AppShell.Header>

      <AppShell.Sidebar width={236} label="主导航">
        <Nav aria-label="主导航">
          {NAV.map((g) => (
            <NavGroup key={g.group} label={g.group}>
              {g.items.map((it) => (
                <NavItem
                  key={it.id}
                  icon={<Icon name={it.icon} />}
                  current={page === it.id}
                  onClick={() => setPage(it.id)}
                >
                  {it.text}
                </NavItem>
              ))}
            </NavGroup>
          ))}
        </Nav>
      </AppShell.Sidebar>

      <AppShell.Main>
        <div style={{ display: page === 'layoutview' ? 'block' : 'none' }}>
          <LayoutViewPage {...shared} active={page === 'layoutview'} />
        </div>
        <div style={{ display: page === 'midpoint' ? 'block' : 'none' }}>
          <MidpointPage {...shared} active={page === 'midpoint'} />
        </div>
        <div style={{ display: page === 'stackup' ? 'block' : 'none' }}>
          <StackupPage {...shared} active={page === 'stackup'} />
        </div>
        <div style={{ display: page === 'stackuptransform' ? 'block' : 'none' }}>
          <StackupTransformPage {...shared} active={page === 'stackuptransform'} />
        </div>
        <div style={{ display: page === 'swap' ? 'block' : 'none' }}>
          <SwapPage {...shared} active={page === 'swap'} />
        </div>
        <div style={{ display: page === 'overwrite' ? 'block' : 'none' }}>
          <OverwritePage {...shared} active={page === 'overwrite'} />
        </div>
        <div style={{ display: page === 'entrywire' ? 'block' : 'none' }}>
          <EntryWirePage {...shared} active={page === 'entrywire'} />
        </div>
        <div style={{ display: page === 'portsync' ? 'block' : 'none' }}>
          <PortSyncPage {...shared} active={page === 'portsync'} />
        </div>
        <div style={{ display: page === 'winding' ? 'block' : 'none' }}>
          <WindingPage {...shared} active={page === 'winding'} />
        </div>
        <div style={{ display: page === 'qcswap' ? 'block' : 'none' }}>
          <QCSwapPage {...shared} active={page === 'qcswap'} />
        </div>
        <div style={{ display: page === 'netclass' ? 'block' : 'none' }}>
          <NetClassPage {...shared} active={page === 'netclass'} />
        </div>
        <div style={{ display: page === 'sympour' ? 'block' : 'none' }}>
          <SymPourPage {...shared} active={page === 'sympour'} />
        </div>
        <div style={{ display: page === 'dedup' ? 'block' : 'none' }}>
          <DedupPage {...shared} active={page === 'dedup'} />
        </div>
        <div style={{ display: page === 'windingconvert' ? 'block' : 'none' }}>
          <WindingConvertPage {...shared} active={page === 'windingconvert'} />
        </div>
        <div style={{ display: page === 'pourcut' ? 'block' : 'none' }}>
          <PourCutPage {...shared} active={page === 'pourcut'} />
        </div>
        <div style={{ display: page === 'coreslot' ? 'block' : 'none' }}>
          <CoreSlotPage {...shared} active={page === 'coreslot'} />
        </div>
        <div style={{ display: page === 'snapshot' ? 'block' : 'none' }}>
          <SnapshotPage {...shared} active={page === 'snapshot'} />
        </div>
      </AppShell.Main>

      <AppShell.Footer>
        <div className={statusError ? 'statusbar statusbar--error' : 'statusbar'}>
          <span className="statusbar__dot" />
          <span className="statusbar__text">{status}</span>
          <span className="appbar__spacer" />
          <span className="statusbar__text" style={{ opacity: 0.6 }}>
            构建 {BUILD_TAG}
          </span>
        </div>
      </AppShell.Footer>
    </AppShell>
  )
}

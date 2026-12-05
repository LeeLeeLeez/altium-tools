# Altium Tools GUI

A desktop toolkit for **Altium Designer** automation. It drives the running
Altium instance through the **eda-agent MCP bridge** (stdio + JSON-RPC), so it
does not depend on the Altium scripting IDE.

The UI follows the **[oink-ui](https://oink-ui.hachiwii.com) style**: React 18 +
Vite + TypeScript, a grouped sidebar, a large content area, soft corners,
hairline borders, no shadows, light/dark themes, and a single accent colour.

> Since 2026-11 the UI is a **local web application**. The backend is still
> plain Python logic (`altium_bridge`, `stackup_*`, `*_script`) exposed through
> `server.py` as a JSON API. The old Tkinter UI is kept in `legacy_tkinter/`
> for reference only.

## Features

| Group | Page | Description |
|---|---|---|
| Project | **Project snapshot** | Scan date folders, preview a timestamped destination, copy the project |
| Schematic | **Port parent/child sync** | Scan the hierarchy, select a child sheet, add or remove sheet entries in every parent sheet symbol |
| Schematic | **Entry batch wiring** | Scan sheets, symbols and entries; batch-add or remove wires and matching net labels outside each symbol |
| PCB | **Layout view** | Persistent HTML board outline (importable); scan refreshes components, free TopOverlay lines/arcs, mounting holes; B1-B5 busbar-frame and Copper2-11 busbar parts grouped as Copper Bar 1-5; QC blocks fixed at 20 devices per Group N Upper/Lower; G_A-G_D driver blocks named; JSON export/import; pan, zoom, layer/label filters |
| PCB | **Midpoint short line** | Draw short lines at the midpoint of two vertical/horizontal tracks |
| PCB | **Stackup design** | Calculate and generate stackups (layer table, MMF chart, results, `.stackup` output) |
| PCB | **Layer swap** | Reorder or swap layer names using the confirmed stackup |
| PCB | **Stackup overwrite** | Clear layer A, then copy layer B into A while keeping B |
| PCB | **Core slot** | Find similar closed TopOverlay contours and add/remove board cutouts |
| PCB | **Copper cutout** | Merge boundary cutouts into the pour outline, or repour internal Polygon Cutouts |
| PCB | **Winding matrix** | Select four boundaries, scan the winding range, copy layers, mirror/translate to the lower post, and delete copied layers |

## Requirements

- **Windows** + **Altium Designer** (tested with AD22 and 25.8.1.18; process
  name `X2`)
- **Python 3.12** (standard library only; Tkinter is not required for the web UI)
- **Node.js 18+ / npm** (only when changing or rebuilding the frontend)
- **Rust toolchain (MSVC)** — only when rebuilding the desktop executable:
  `https://static.rust-lang.org/rustup/dist/x86_64-pc-windows-msvc/rustup-init.exe`
  ```bat
  rustup-init.exe -y --profile minimal --default-toolchain stable-x86_64-pc-windows-msvc --no-modify-path
  ```
  Also requires **Microsoft C++ Build Tools** (MSVC v143 + Windows SDK) and
  **Edge WebView2 Runtime** (included with Windows 11).
- **eda-agent** (the MCP server this UI drives) is **installed separately** — it is not
  bundled in the installer and is **not auto-discovered** (a machine can hold several
  copies; picking the wrong one silently talks to the wrong Altium). Point the app at it
  once with the **「指定 eda-agent」** button in the title bar, or
  `python doctor_eda_agent.py --set "D:\path\to\eda-agent"`. The bridge then starts it
  as a child process (`python -m eda_agent --headless`).

## 在另一台设备上部署（Deploying on another machine）

安装包装的只是**本工具**（前端 + Python 业务层）。下面这些东西**不在安装包里**，
缺一个都会表现为「连不上 / 找不到 eda-agent」：

| # | 依赖 | 装法 | 验证 |
|---|---|---|---|
| 1 | **Python 3.12 x64** | 官网安装包，安装时勾 *Add python.exe to PATH* | `python -V` → 3.12.x |
| 2 | **Altium Designer** | 正常安装，进程名 `X2.EXE` | 任务管理器能看到 `X2.EXE` |
| 3 | **eda-agent 0.8.1+** | `git clone https://github.com/salitronic/eda-agent` → `cd eda-agent` → `python -m venv .venv` → `.venv\Scripts\pip install -e .` | `.venv\Scripts\python.exe -c "import eda_agent;print(eda_agent.__version__)"` |
| 4 | **Altium 端脚本** | `.venv\Scripts\eda-agent.exe install-scripts` | 生成 `%USERPROFILE%\EDA Agent\scripts\Altium_API.PrjScr` |
| 5 | **本工具安装包** | `AltiumTools_2.0.0_x64-setup.exe` | 双击能打开界面 |
| 5.5 | *(可选)* **shapely** | `python -m pip install shapely` | 只有「铺铜挖空/切缝」需要；缺了不影响启动 |
| 6 | **指定 eda-agent 目录** | 界面顶栏点 **「指定 eda-agent」**，选中第 3 步的仓库根目录；或命令行 `python doctor_eda_agent.py --set "D:\...\eda-agent"` | 顶栏徽标变绿 / `doctor_eda_agent.py` 显示 `ok: True`、版本 `0.8.3` |

> **为什么不自动搜索**：一台机器上常有多份 eda-agent（本机就同时有 0.6.1 和 0.8.3），
> 自动挑错版本会静默连到错误的 Altium 上；所以只认你指定的那份，记在
> `%LOCALAPPDATA%\AltiumTools\eda_agent_path.json`，下次直接复用。

### 每次开 Altium 要手工做的两步（一次注册，每次启动）

1. **注册脚本工程（一次性）**：`DXP → Preferences → Scripting System → Global Projects
   → Install from file → 选 %USERPROFILE%\EDA Agent\scripts\Altium_API.PrjScr`
2. **启动轮询（每次）**：`File → Run Script... → Altium_API → Dispatcher.pas → StartMCPServer → Run`
   （工具集点「连接 Altium」时也会尝试自动拉起，但 Altium 弹了对话框就会失败）

### 把 eda-agent 也注册给 AI 客户端（可选）

只有想让 WorkBuddy / 其他 MCP 客户端**直接**驱动 Altium 时才需要（本工具集自己不需要）：

```bat
python doctor_eda_agent.py --write-mcp
```

它会往 `~/.workbuddy/mcp.json` 写一条 `eda-agent`（先自动备份），条目形如
`{"command": "...\eda-agent.exe", "args": ["--no-dashboard", "serve"]}`；
写完要重开对话让客户端重新加载 / 重新信任该 MCP。

### 常见报错对照

| 现象 | 原因 | 处理 |
|---|---|---|
| 顶栏徽标红色「未指定 eda-agent」 | 第 6 步没做 | 点「指定 eda-agent」选软件目录 |
| 指定后报「import eda_agent 失败」 | 选错了目录（不是 eda-agent 的 .venv） | 选 eda-agent 仓库根目录，或 `.venv\Scripts\python.exe` |
| 指定后报「没找到 eda-agent 的 Python」 | 选的是上级目录 / 还没建 venv | 先 `python -m venv .venv` + `pip install -e .`，再选仓库根 |
| 版本显示 < 0.8.1（提示 too_old） | 指向了旧的那份 | 换 0.8.1+ 的目录重新指定 |
| 徽标「后端未启动」 | 系统没有 Python 3.12，或缺 shapely 以外的依赖 | 装 Python 3.12 x64；看 `%TEMP%\altium_backend.log` |
| 徽标「后端版本过旧」 | 装的是 2.0.0 旧包 | 换 2.0.1+ 安装包（状态栏右下角显示构建号） |
| 「EDA Agent 未启动」 | Altium 里没跑 StartMCPServer | 见上面「每次启动」第 2 步 |
| 界面打不开 / 白屏 | 系统没有 Python 3.12 或 WebView2 | 装第 1 步；Win10 装 WebView2 Runtime |

## Running

### Option 1: Desktop shortcut (recommended)

```bat
run-web.cmd
```

The launcher restarts the backend, waits for port 8765, then opens the UI in an
Edge app window. The desktop shortcut uses `run-web-silent.vbs` so no console
window appears.

### Option 2: Command line

```bat
python server.py
python server.py --port 9000 --no-browser
```

### Option 3: Frontend development

```bat
:: terminal 1 - backend
python server.py --no-browser

:: terminal 2 - frontend on 5173, API proxied to 8765
cd web
npm install
npm run dev
```

### 打包安装包（务必用这个入口）

```bat
:: 同步 resources → tauri build → 逐字节自检
python build_installer.py
```

> 别直接 `npx tauri build`：Tauri 把 `bundle.resources` 平铺到 `target/release/` 时**不覆盖同名文件**，
> 改过的 `server.py` / `api/*.py` 会被上次的旧副本顶掉，打出来的包「前端新、后端旧」。
> `build_installer.py` 会先同步再自检，不一致直接报错。

### Rebuild the frontend

```bat
cd web
npm install
npm run build
```

The output is written to `web/dist/` and served by `server.py`.

### Desktop build (Tauri)

```bat
cd web
npm install
npm run tauri:build
npm run tauri:build -- --no-bundle
```

Use `npm run tauri:build`, not a bare `cargo build --release`: the Tauri CLI
embeds `web/dist` and removes `build.devUrl`.

## Layout

```text
altium_tools/
├── server.py                  # HTTP server: JSON API + static frontend
├── api/                       # Backend services
│   ├── paths.py               # Paths: outputs, config, frontend dist
│   ├── config_store.py        # Merge-on-write config storage
│   ├── bridge_service.py      # Altium MCP bridge singleton
│   ├── midpoint_service.py    # Midpoint short lines
│   ├── stackup_service.py     # Stackup state machine
│   ├── swap_service.py        # Layer swap script generation
│   ├── overwrite_service.py   # Layer overwrite script generation
│   ├── snapshot_service.py    # Project snapshots
│   ├── schport_service.py     # Parent/child sheet port sync
│   ├── schwire_service.py     # Entry batch wiring
│   └── winding_service.py     # Winding scan, copy, mirror, translate, delete
├── web/                       # React 18 + Vite + TypeScript frontend
│   ├── src/App.tsx            # App shell and navigation
│   ├── src/pages/             # Feature pages
│   └── src-tauri/             # Tauri v2 desktop shell
├── altium_bridge.py           # eda-agent MCP stdio bridge
├── stackup_design.py          # Stackup calculations
├── stackup_build.py           # Stackup generation
├── stackup_file.py            # .stackup text format
├── swap_script.py             # Layer swap script generation
├── overwrite_script.py        # Layer overwrite script generation
├── snapshot_core.py           # Snapshot core
├── legacy_tkinter/            # Legacy Tkinter UI (reference only)
└── altium_tools_config.json   # Persisted settings
```

## HTTP API

| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | Health check and bridge status |
| GET/PUT | `/api/config` | Read/merge/write configuration |
| GET | `/api/bridge/status` | Altium bridge status |
| POST | `/api/bridge/connect` | Connect or reconnect Altium |
| GET | `/api/layout` | Cached board outline and component placement |
| POST | `/api/layout/scan` | Scan the active PCB outline and components |
| POST | `/api/layout/outline` | Import a board outline from an HTML SVG path |
| GET/POST | /api/layout/export | Export versioned JSON (POST accepts a target folder) |
| POST | `/api/layout/import` | Restore a layout from exported JSON |
| GET | `/api/pcb/stackup` | Current PCB copper layers |
| POST | `/api/coreslot/scan` `create` `delete` | Find contours and manage board cutouts |
| POST | `/api/pourcut/scan` `apply` | Inspect and merge copper cutouts |
| POST | `/api/winding/scan` | Scan the winding range and build a copy plan |
| POST | `/api/winding/apply` | Copy source layers within the upper post |
| POST | `/api/winding/read_axis` | Read the selected horizontal mirror line |
| POST | `/api/winding/read_shift` | Read the Y offset from two selected components |
| POST | `/api/winding/operate` | Run mirror + translation and return the lower-layer scan |
| POST | `/api/winding/delete` | Delete selected copied layers |
| POST | `/api/schport/scan` `sync` | Scan hierarchy and sync parent sheet entries |
| POST | `/api/schwire/scan` `apply` | Scan symbols/entries and add or remove wires/labels |
| POST | `/api/midpoint/read` `draw` | Read selection and draw midpoint lines |
| GET/POST | `/api/stackup/*` | Stackup state, parameters, templates, confirm/write |
| POST | `/api/swap/validate` `generate` | Validate and generate layer swap scripts |
| POST | `/api/overwrite/validate` `generate` | Validate and generate overwrite scripts |
| GET/POST | `/api/snapshot/*` | Scan, plan, create, browse and reveal snapshots |

Errors use `{"ok": false, "error": "...", "hint": "..."}`. A bridge timeout
returns HTTP 504 with the `altium_bridge.BridgeTimeout.HINT` guidance.

## Notes

- Deep links: `http://127.0.0.1:8765/?page=stackup` opens a page directly.
- The frontend is responsive: three/two-column layouts collapse to one column
  on narrow screens, and tables avoid horizontal scrolling at common resolutions.
- When the Altium MCP polling loop is interrupted, restart it from
  `File > Run Script > Altium_API > Dispatcher.pas > StartMCPServer`.

## License

MIT

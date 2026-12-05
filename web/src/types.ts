/** 后端返回的数据结构（与 Python 端 api/*.py 一一对应）。 */

export interface PageProps {
  /** 往底部状态栏写一行（普通消息）。 */
  setStatus: (msg: string) => void
  /** 往底部状态栏写一行（错误，会把状态点变红）。 */
  setStatusError: (msg: string) => void
  /** 当前页是否可见 —— 页面在不可见时刷新数据。 */
  active: boolean
}

/* ------------------------------------------------------------------ 通用 */
export interface Config {
  [key: string]: string | number | boolean | string[] | undefined
}

/* ------------------------------------------------------------ 画中点短线 */
export interface MidpointSpec {
  orient: 'v' | 'h'
  tab: string
  title: string
  hint: string
  require: string
  startLabel: string
  button: string
  word: string
  keys: string[]
  legacy: string[]
  defaults: string[]
}

export interface MidpointMeta {
  presets: { label: string; value: number }[]
  layers: string[]
  specs: { v: MidpointSpec; h: MidpointSpec }
}

export interface TrackInfo {
  layer: string
  x1: number
  y1: number
  x2: number
  y2: number
  width: number
  objectId: string
  vertical: boolean
  horizontal: boolean
  row: string
}

/* ---------------------------------------------------------------- 叠层 */
export interface StackupRow {
  i: number
  name: string
  type: string
  typeLabel: string
  oz: number
  ozText: string
  gap: number | null
}

export interface StackupResult {
  total: number
  cu: number
  diel: number
  simTotal: number
  cuSim?: number
  dielSim?: number
  mode: string
  ATp: number
  ATs: number
  iface: number
  errors: string[]
  counts: Record<string, number>
  mmf: { peak: number; integral: number; sym: number }
  labels: string[]
  names: string[]
  text: string
}

export interface MmfSeries {
  state: number
  mmfAfter: number[]
  peak?: number
  integral?: number
  net?: number
}

export interface StripItem {
  index: number
  type: string
  label: string
  color: string
}

export interface StackupState {
  ok: boolean
  params: Record<string, string>
  rect: string
  cumode: string
  seq: string[]
  names: string[]
  rows: StackupRow[]
  result: StackupResult | null
  mmfSeries: MmfSeries[]
  strip: StripItem[]
  confirmed: { names: string[] | null; seq: string[] | null; label: string }
  template: { srcFile: string | null; label: string; copper: number; dielectric: number }
  cuMode: { globalEditable: boolean; perLayerEditable: boolean }
  typeLabels: { value: string; label: string }[]
  cuChoices: string[]
  error: string | null
}

/* ------------------------------------------------------------ 层交换等 */
export interface CopperLayer {
  name: string
  order?: number
  copper_thickness_mils?: number
}

export interface PcbStackup {
  board: string
  copper: CopperLayer[]
  all: CopperLayer[]
}

export interface GeneratedScript {
  ok: boolean
  pasPath: string
  prjPath: string
  stem: string
  candidates?: number
  bytes: number
  procedure: string
  reportFile: string
  log: string[]
  repour?: boolean
  repourMode?: string
  copyMode?: string
  symA?: string
  symB?: string
}

/* ------------------------------------------------------------ 工程快照 */
export interface SnapshotInfo {
  date: string
  hhmm: string
  path: string
  rel: string
  mtime: number
  mtimeText: string
}

export interface SnapshotScan {
  ok: boolean
  root: string
  snaps: SnapshotInfo[]
  source: SnapshotInfo | null
  note: string | null
  dates: { date: string; snaps: SnapshotInfo[] }[]
  counts: { dates: number; snaps: number }
}

export interface SnapshotPlan {
  root: string
  src: string
  ts: string
  today: string
  todayDir: string
  dst: string
  keepProj: string | null
  pcbNote: string | null
  files: { rel: string; abs: string; size: number }[]
  skippedDirs: { rel: string; nfiles: number; nbytes: number }[]
  skippedFiles: { rel: string; size: number }[]
  renames: { from: string; to: string }[]
  totalBytes: number
  skippedBytes: number
  human: string
  prjpcb: string | null
}


/* ------------------------------------------------------------ 磁芯挖槽 */
export interface CoreSlotRow {
  id: number
  center: [number, number]
  size: [number, number]
  edges: number
  track_count?: number
  arc_count?: number
  closed: boolean
  has_overlay?: boolean
  has_cutout: boolean
  cutout_name: string
}

export interface CoreSlotSummary {
  total: number
  existing: number
  missing: number
  overlay_existing?: number
}

export interface CoreSlotScan {
  ok: boolean
  doc: string
  sample: { center: [number, number]; size: [number, number]; edges: number }
  rows: CoreSlotRow[]
  summary: CoreSlotSummary
  lines: string[]
}

export interface CoreSlotAction {
  ok: boolean
  created?: number
  deleted?: number
  deleted_loops?: number
  deleted_tracks?: number
  deleted_arcs?: number
  skipped?: number
  missing?: number
  failed?: number
  rows: CoreSlotRow[]
  summary: CoreSlotSummary
  lines: string[]
}


/* ------------------------------------------------------------ 铺铜挖空 */
export interface PourCutInfo {
  ok: boolean
  pour: { name: string; layer: string; net: string; vertices: number; bbox_mm: number[] }
  cutouts: { points: number; bbox_mm: number[] }[]
  merged_vertices: number | null
  mode?: 'merged_outline'
  slits?: number
  can_apply?: boolean
  lines?: string[]
}

export interface PourCutApply {
  ok: boolean
  pour: string
  vertices: number
  mode?: 'merged_outline'
  slits?: number
  lines: string[]
}

/** 缝宽指定：铺铜上的一条细长挖空（轮廓里的缝或板上的 cutout） */
export interface SlitItem {
  source: 'outline' | 'cutout'
  bbox_mm: number[]
  center_mm: number[]
  width_mm: number
  length_mm: number
  angle_deg: number
  straight: boolean
}

export interface SlitScan {
  ok: boolean
  pour: {
    name: string
    layer: string
    net: string
    vertices: number
    bbox_mm: number[]
  }
  slits: SlitItem[]
  lines?: string[]
}

export interface SlitApply {
  ok: boolean
  pour: string
  layer: string
  net: string
  x_mm: number
  width_mm: number
  old_width_mm: number
  changed?: boolean
  lines: string[]
}


/* ------------------------------------------------------------ 绕组矩阵绘制 */
export interface WindingDest {
  layer: string
  label: string
  tag: string
}

export interface WindingMapping {
  source: string
  source_label: string
  destinations: WindingDest[]
}

export interface WindingElement {
  type: string
  name: string
  layer: string
  layer_label: string
  net: string
  bbox_mm: number[]
}

export interface WindingScan {
  ok: boolean
  token: string
  left: { designator: string; layer: string }
  right: { designator: string; layer: string }
  range_mm: number[]
  bottom_line_y: number
  top_line_y: number
  mapping: WindingMapping[]
  copy_count: number
  layers: { layer: string; layer_label: string; count: number }[]
  elements: WindingElement[]
  lines?: string[]
}

export interface WindingApply {
  ok: boolean
  created_polygons: number
  created_fills: number
  skipped: number
  failed: number
  lines: string[]
}


export interface WindingDelete {
  ok: boolean
  deleted: {
    layer: string
    layer_label: string
    polygons: number
    fills: number
    vias: number
  }[]
  lines: string[]
}


export interface WindingMirror {
  ok: boolean
  axis: string
  axis_value: number
  net_pairs: number
  created_polygons: number
  created_fills: number
  created_vias: number
  synced_nets: number
  skipped: number
  failed: number
  lines: string[]
}


/* ------------------------------------------------------------ port 父子图同步 */
export interface PortSheet {
  file_path: string
  file_name: string
  ports: { name: string; io_type: string }[]
  parents: { file_path: string; file_name: string; sheet_symbol: string }[]
  port_count: number
  parent_count: number
}

export interface PortScan {
  ok: boolean
  project_path: string
  sheets: PortSheet[]
  lines?: string[]
}

export interface PortSync {
  ok: boolean
  child: string
  added: number
  deleted: number
  lines: string[]
}


/* ------------------------------------------------------------ entry 批量连线 */
export interface EntryInfo {
  name: string
  side: string
  x: number
  y: number
}

export interface SymbolInfo {
  sheet_name: string
  file_name: string
  x1: number
  y1: number
  x2: number
  y2: number
  entries: EntryInfo[]
}

export interface EntrySheet {
  file_path: string
  file_name: string
  parents: string[]
  symbols: SymbolInfo[]
}

export interface EntryScan {
  ok: boolean
  project_path: string
  sheets: EntrySheet[]
  lines?: string[]
}

export interface EntryApply {
  ok: boolean
  added_wires: number
  added_labels: number
  deleted_wires: number
  deleted_labels: number
  lines: string[]
}

/* --------------------------------------------------- pcb_winding流程化转换 */
export interface WindingConvertBounds {
  left: number
  right: number
  bottom: number
  top: number
  width: number
  height: number
}

export interface WindingConvertLineDetail {
  side: 'left' | 'right' | 'bottom' | 'top'
  label: string
  layer: string
  coord_mil: number
  coord_mm: number
  x1: number
  y1: number
  x2: number
  y2: number
  length_mm: number
}

export interface WindingConvertReadBounds {
  ok: boolean
  doc: string
  bounds_mil: WindingConvertBounds
  bounds_mm: WindingConvertBounds
  current_outline_mil: WindingConvertBounds | null
  current_outline_mm: WindingConvertBounds | null
  lines_detail: WindingConvertLineDetail[]
  logs: string[]
}

export interface WindingConvertPreview {
  ok: boolean
  mode: string
  tolerance_mil: number
  seconds: number
  total_all: number
  total_outside: number
  summary: { key: string; label: string; total: number; outside: number; keep: number }[]
  samples: { type: string; label: string; name: string; layer: string; center_mm: [number, number] }[]
  logs: string[]
}

export interface WindingConvertApply {
  ok: boolean
  board_resized: boolean
  total_deleted: number
  ref_deleted: number
  by_type: { key: string; label: string; deleted: number }[]
  bounds_mil: WindingConvertBounds
  bounds_mm: WindingConvertBounds
  new_outline_mil: WindingConvertBounds | null
  new_outline_mm: WindingConvertBounds | null
  errors: string[]
  seconds: number
  logs: string[]
}

export interface WindingConvertConnectorTarget {
  seq: number
  block_index: number
  block: string
  row: 'top' | 'bottom'
  row_label: string
  layer: string
  layer_label: string
  name: string
  transform: string
  status: 'template' | 'exists' | 'pending'
  status_label: string
  coverage_ok: boolean
  coverage_note: string
  bbox_mm: [number, number, number, number]
}

export interface WindingConvertStep2Read {
  ok: boolean
  token: string
  doc: string
  seconds: number
  template: {
    name: string
    layer: string
    net: string
    vertices: number
    pour_over: boolean
    remove_dead: boolean
    area_mm2: number
    size_mm: [number, number]
    bbox_mm: [number, number, number, number]
    source_block: string
    source_row: string
  }
  y_mid_mil: number
  y_mid_mm: number
  anchor_source: string
  block_count: number
  summary: {
    total: number
    template: number
    exists: number
    pending: number
    coverage_ok: number
  }
  targets: WindingConvertConnectorTarget[]
  logs: string[]
}

export interface WindingConvertStep2Apply {
  ok: boolean
  created: number
  skipped: number
  failed: number
  repoured: number
  seconds: number
  logs: string[]
}

export interface WindingConvertStep2Clear {
  ok: boolean
  deleted: number
  seconds: number
  logs: string[]
}

export interface WindingConvertStep3Connector {
  seq: number
  name: string
  layer: string
  layer_label: string
  net: string
  source_tag: string
  area_mm2: number
  bbox_mm: [number, number, number, number]
  copper_pieces: number
  need_update: boolean
}

export interface WindingConvertStep3Scan {
  ok: boolean
  doc: string
  seconds: number
  target_net: string
  net_exists: boolean
  component_count: number
  component_by_layer: Record<string, number>
  component_by_pattern: { pattern: string; count: number }[]
  connector_summary: {
    total: number
    need_update: number
    already_ok: number
  }
  connectors: WindingConvertStep3Connector[]
  logs: string[]
}

export interface WindingConvertStep3Apply {
  ok: boolean
  target_net: string
  components_deleted: number
  components_remaining: number
  connectors_found: number
  connectors_updated: number
  connectors_skipped: number
  connectors_failed: number
  repoured: number
  poured_with_copper: number
  seconds: number
  logs: string[]
}

export interface WindingConvertStep4Scan {
  ok: boolean
  doc: string
  seconds: number
  jp_pattern: string
  target_net: string
  target_exists: boolean
  delete_net: string
  delete_exists: boolean
  reassign: {
    net_count: number
    vias: number
    polygons: number
    breakdown: { net: string; vias: number; polygons: number }[]
  }
  delete: {
    pads: number
    vias: number
    polygons: number
    total: number
    pad_details: { name: string; layer: string; x_mm: number; y_mm: number; hole_mm: number }[]
    poly_by_layer: Record<string, number>
  }
  logs: string[]
}

export interface WindingConvertStep4Apply {
  ok: boolean
  target_net: string
  delete_net: string
  jp_vias_updated: number
  jp_polys_updated: number
  del_pads: number
  del_vias: number
  del_polys: number
  del_total: number
  repoured: number
  seconds: number
  logs: string[]
}

export interface WindingConvertStep5Scan {
  ok: boolean
  doc: string
  seconds: number
  keep_requested: string[]
  missing_keep: string[]
  summary: {
    total: number
    keep: number
    delete: number
    delete_empty: number
    delete_with_objects: number
  }
  kept: { net: string; objects: number; action: string }[]
  to_delete: { net: string; objects: number; has_comma: boolean; action: string }[]
  logs: string[]
}

export interface WindingConvertStep5Apply {
  ok: boolean
  deleted: number
  skipped_connected: number
  skipped_nets: string[]
  remaining_nets: string[]
  errors?: string[]
  seconds: number
  logs: string[]
}

export interface WindingConvertStep6ReadVia {
  ok: boolean
  net: string
  size_mil: number
  hole_size_mil: number
  low_layer: string
  high_layer: string
  dx_mil: number
  dy_mil: number
  matched_group: number | null
  logs: string[]
}

export interface WindingConvertStep6Target {
  group: number
  frame_bbox_mm: [number, number, number, number]
  frame_size_mm: [number, number]
  slot_name: string
  x_mil: number
  y_mil: number
  x_mm: number
  y_mm: number
  status: 'exists' | 'pending'
  status_label: string
}

export interface WindingConvertStep6Scan {
  ok: boolean
  doc: string
  seconds: number
  silk_layer: string
  net: string
  net_exists: boolean
  size_mil: number
  hole_size_mil: number
  low_layer: string
  high_layer: string
  anchor: string
  dx_mil: number
  dy_mil: number
  summary: {
    total: number
    exists: number
    pending: number
  }
  targets: WindingConvertStep6Target[]
  logs: string[]
}

export interface WindingConvertStep6Apply {
  ok: boolean
  placed: number
  skipped: number
  failed: number
  total: number
  seconds: number
  logs: string[]
}

export interface WindingConvertStep6Delete {
  ok: boolean
  deleted: number
  net: string
  errors?: string[]
  seconds: number
  logs: string[]
}

export interface WindingConvertStep7Via {
  seq: number
  net: string
  pair: string
  pair_label: string
  x_mil: number
  y_mil: number
  x_mm: number
  y_mm: number
  status: 'exists' | 'pending'
  status_label: string
}

export interface WindingConvertStep7Cut {
  layer: string
  net: string
  name: string
  pair: string
  pair_label: string
  avoid_label: string
  open_side: string
  orig_vertices: number
  new_vertices: number
  cut_area_mm2: number
  need_cut: boolean
  status: 'pending' | 'already_cut'
  status_label: string
}

export interface WindingConvertStep7Scan {
  ok: boolean
  doc: string
  seconds: number
  summary: {
    vias_total: number
    vias_pending: number
    vias_exists: number
    cuts_total: number
    cuts_pending: number
    cuts_exists: number
  }
  vias: WindingConvertStep7Via[]
  cuts: WindingConvertStep7Cut[]
  logs: string[]
}

export interface WindingConvertStep7Apply {
  ok: boolean
  vias_placed: number
  vias_skipped: number
  cuts_applied: number
  cuts_skipped: number
  repoured: number
  seconds: number
  logs: string[]
}

export interface WindingConvertStep7Reset {
  ok: boolean
  vias_deleted: number
  polys_filled: number
  repoured: number
  seconds: number
  logs: string[]
}

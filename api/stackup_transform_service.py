"""叠层结构改造 —— 基于源/目标叠层 JSON 自动拷贝 PCB、改叠层并重绘各层元素。

典型流程：
  1. 用户在 Altium Designer 中打开某个叠层的源 PCB（例如 18 层不完全交错）。
  2. 选定该 PCB 对应的「源叠层 JSON」以及想要转换成的「目标叠层 JSON」
     （schema: matrix-transformer-stackup）。
  3. 调用 `preview()`：读取当前 PCB 实测叠层、各层铜皮元素和盲埋孔，校验源 PCB 与
     源 JSON 是否一致，计算目标每一层的铜厚/介质/来源层映射方案（支持用户手动覆写）。
  4. 调用 `execute()`：
     a) 内存快照源 PCB 各层的铜皮元素（Polygon / Cutout / Fill / Arc / Track / Region）；
     b) 通过 `pcb_save_copy_as` 拷贝一份新 `.PcbDoc`，打开并校验焦点已切换到复制件
        （绝对不修改源 PCB）；
     c) 若层数缩减，先调整尾层盲埋孔并清空将被删除的铜层；
     d) 调用 `pcb_make_layer_stack` 修改铜层数量、层名、逐层铜厚、逐段介质厚度/材料，
        并同步 Layer Stack Manager；新增铜层时自动保存→关闭→重开以注册过孔；
     e) 若层数增加且勾选盲埋孔延伸，自动将跨内层盲埋孔延伸至新最底层内层；
     f) 对内容有变化或新增的目标层：清空旧铜皮，按映射绘制 Cutout / Region / Track /
        Arc / Fill / Polygon（保持 PourOver / RemoveDead 属性），完全一致的层智能原地保留；
     g) 重铺多边形、刷新并保存复制件，返回前后对照验证报告。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from typing import Any

import stackup_design as D

from . import bridge_service
from . import config_store
from .stackup_service import TYPE_COLOR

UM_PER_MIL = 25.4
OZ_TO_UM = 35.0
DEFAULT_JSON_DIR = r"E:\project\800-6\AI_train\calcu_html\json"

_COPPER_DELETE_TYPES = (
    "ePolyObject",
    "eRegionObject",
    "eFillObject",
    "eArcObject",
    "eTrackObject",
    "eTextObject",
)


# ==================================================================== 通用辅助
def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)) if p else ""


def _internal_layer_name(layer_id: int) -> str:
    """Altium 物理层 id → 内部脚本层名（TopLayer / MidLayerN / BottomLayer）。"""
    if layer_id == 1:
        return "TopLayer"
    if layer_id == 32:
        return "BottomLayer"
    if 2 <= layer_id <= 31:
        return f"MidLayer{layer_id - 1}"
    if 39 <= layer_id <= 54:
        return f"InternalPlane{layer_id - 38}"
    return f"Layer{layer_id}"


def _infer_type_from_layer_name(name: str, order: int, total: int) -> str:
    """从 PCB 显示层名推断类型（如 L1_B / L1-B -> B，L2_A -> A，L3_P -> P，top/Bot -> G）。"""
    s = (name or "").strip()
    m = re.search(r"[_\-\s]([ABPSG])$", s, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    low = s.lower()
    if low in ("top", "toplayer", "bot", "bottom", "bottomlayer", "gnd", "g1", "g2"):
        return "G"
    if order == 1 or order == total:
        return "G"
    return ""


def _gap_um(type_a: str, type_b: str, d_pp: float, d_ss: float, d_ps: float) -> float:
    """两相邻铜层间的介质厚度（µm）：P-P 用 dPP；P 与任意副边/地层（A/B/S/G）用 dPS；其余用 dSS。"""
    a = (type_a or "").upper()
    b = (type_b or "").upper()
    if a == "P" and b == "P":
        return d_pp
    if a == "P" or b == "P":
        return d_ps
    return d_ss


def _safe_filename_stem(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name or "target"))[0].strip()
    stem = re.sub(r'[<>:"/\\|?*]+', "_", stem)
    return stem or "transformed"


def _compute_layer_names(seq_top_to_bottom: list[str],
                         src_top_name: str = "top",
                         src_bot_name: str = "Bot") -> list[str]:
    """按 Top-to-Bottom 序列生成目标铜层显示名（兼容现有 stackup_design 约定）。"""
    n = len(seq_top_to_bottom)
    if n < 2:
        raise ValueError("叠层至少需要 2 层铜（顶层和底层）")
    # stackup_design.layer_names 约定：首尾为 top / Bot，中间为 L1_X .. L{n-2}_X
    names = list(D.layer_names(seq_top_to_bottom))
    if src_top_name and src_top_name.lower() in ("top", "toplayer", "top layer"):
        names[0] = src_top_name
    if src_bot_name and src_bot_name.lower() in ("bot", "bottom", "bottomlayer", "bottom layer"):
        names[-1] = src_bot_name
    return names


# ==================================================================== JSON 解析
def parse_stackup_json(
    path: str | None = None,
    data: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    """读取并规范化一份 `matrix-transformer-stackup` JSON（统一转成 Top-to-Bottom）。"""
    raw: Any = None
    source_name = ""
    source_path = ""
    if data is not None:
        if isinstance(data, str):
            raw = json.loads(data)
        elif isinstance(data, dict):
            raw = data
        else:
            raise ValueError("JSON 数据格式不正确")
        source_name = str(raw.get("_name") or "inline.json")
    elif path:
        source_path = os.path.abspath(path)
        if not os.path.isfile(source_path):
            raise FileNotFoundError(f"找不到叠层 JSON 文件：{source_path}")
        with open(source_path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        source_name = os.path.basename(source_path)
    else:
        raise ValueError("请提供叠层 JSON 文件路径或内容")

    if not isinstance(raw, dict):
        raise ValueError("叠层 JSON 顶层必须是对象")

    cfg = raw.get("config") or {}
    stk = raw.get("stackup") or {}
    thick = raw.get("thickness") or {}

    raw_layers = stk.get("layers") or []
    seq_raw = stk.get("seq") or []
    labels_raw = stk.get("labels") or []
    cu_oz_raw = stk.get("perLayerCu_oz") or []

    if not raw_layers and seq_raw:
        # 兼容仅有 seq / labels / perLayerCu_oz 的精简 JSON
        for i, t in enumerate(seq_raw):
            oz = float(cu_oz_raw[i]) if i < len(cu_oz_raw) else float(
                cfg.get("cuP_oz", 2) if t == "P"
                else (cfg.get("cuG_oz", 2) if t == "G" else cfg.get("cuS_oz", 2))
            )
            raw_layers.append({
                "layer": i + 1,
                "type": str(t).upper(),
                "label": str(labels_raw[i]) if i < len(labels_raw) else f"{t}{i+1}",
                "cu_oz": oz,
                "cu_um": round(oz * OZ_TO_UM, 4),
            })

    if len(raw_layers) < 2:
        raise ValueError(f"叠层 JSON「{source_name}」层数不足 2 层（读取到 {len(raw_layers)} 层）")

    order = str(stk.get("order") or "bottom-to-top").strip().lower()
    ordered = list(reversed(raw_layers)) if order == "bottom-to-top" else list(raw_layers)

    d_pp = float(cfg.get("dPP_um", 70))
    d_ss = float(cfg.get("dSS_um", 70))
    d_ps = float(cfg.get("dPS_um", 200))

    seq_tb = [str(x.get("type", "")).strip().upper() for x in ordered]
    display_names = _compute_layer_names(seq_tb)

    layers_tb: list[dict[str, Any]] = []
    cu_total_um = 0.0
    diel_total_um = 0.0
    ps_interfaces = 0

    for idx, item in enumerate(ordered):
        t = str(item.get("type", "")).strip().upper()
        lbl = str(item.get("label") or f"{t}{idx + 1}").strip()
        cu_oz = item.get("cu_oz")
        cu_um = item.get("cu_um")
        if cu_um is None and cu_oz is not None:
            cu_um = float(cu_oz) * OZ_TO_UM
        elif cu_oz is None and cu_um is not None:
            cu_oz = float(cu_um) / OZ_TO_UM
        elif cu_um is None and cu_oz is None:
            cu_oz = float(cfg.get("cuP_oz", 2) if t == "P"
                          else (cfg.get("cuG_oz", 2) if t == "G" else cfg.get("cuS_oz", 2)))
            cu_um = cu_oz * OZ_TO_UM
        cu_oz_f = float(cu_oz)
        cu_um_f = float(cu_um)
        cu_mil_f = round(cu_um_f / UM_PER_MIL, 4)
        cu_total_um += cu_um_f

        gap_after_um: float | None = None
        gap_after_mil: float | None = None
        gap_diel_type: str | None = None
        if idx < len(ordered) - 1:
            next_t = str(ordered[idx + 1].get("type", "")).strip().upper()
            g_um = _gap_um(t, next_t, d_pp, d_ss, d_ps)
            gap_after_um = round(g_um, 4)
            gap_after_mil = round(g_um / UM_PER_MIL, 4)
            gap_diel_type = "core" if idx % 2 == 0 else "prepreg"
            diel_total_um += g_um
            if (t == "P" and next_t in ("A", "B", "S")) or (next_t == "P" and t in ("A", "B", "S")):
                ps_interfaces += 1

        layers_tb.append({
            "order": idx + 1,
            "type": t,
            "label": lbl,
            "name": display_names[idx],
            "cu_oz": cu_oz_f,
            "cu_um": round(cu_um_f, 4),
            "cu_mil": cu_mil_f,
            "gap_after_um": gap_after_um,
            "gap_after_mil": gap_after_mil,
            "gap_diel_type": gap_diel_type,
            "color": TYPE_COLOR.get(t, "#94A3B8"),
        })

    counts = {k: seq_tb.count(k) for k in ("P", "A", "B", "S", "G")}
    strip = [{
        "index": l["order"],
        "type": l["type"],
        "label": l["label"],
        "color": l["color"],
    } for l in layers_tb]

    return {
        "name": source_name,
        "path": source_path,
        "schema": raw.get("schema", ""),
        "totalLayers": len(layers_tb),
        "rect": str(cfg.get("rect") or "fullwave"),
        "cuMode": str(cfg.get("cuMode") or "global"),
        "Lp": int(cfg.get("Lp", counts["P"])),
        "Ls": int(cfg.get("Ls", counts["A"] + counts["B"] + counts["S"])),
        "Lgnd": int(cfg.get("Lgnd", counts["G"])),
        "Np": cfg.get("Np"),
        "Ns": cfg.get("Ns"),
        "dPP_um": d_pp,
        "dSS_um": d_ss,
        "dPS_um": d_ps,
        "counts": counts,
        "topToBottom": " - ".join(l["label"] for l in layers_tb),
        "thickness": {
            "total_mm": round(float(thick.get("total_mm", (cu_total_um + diel_total_um) / 1000.0)), 4),
            "cu_mm": round(float(thick.get("cu_mm", cu_total_um / 1000.0)), 4),
            "diel_mm": round(float(thick.get("diel_mm", diel_total_um / 1000.0)), 4),
            "calc_total_mm": round((cu_total_um + diel_total_um) / 1000.0, 4),
            "interfaces": int(thick.get("interfaces", ps_interfaces)),
        },
        "layers": layers_tb,
        "strip": strip,
    }


def list_json_dir(folder: str | None = None) -> dict[str, Any]:
    """扫描目录中的叠层 JSON 文件并返回摘要列表。"""
    cfg = config_store.get_config()
    target_dir = (folder or "").strip() or str(cfg.get("stk_xform_json_dir") or "").strip()
    if not target_dir and os.path.isdir(DEFAULT_JSON_DIR):
        target_dir = DEFAULT_JSON_DIR
    if not target_dir or not os.path.isdir(target_dir):
        return {
            "ok": True,
            "dir": target_dir,
            "exists": False,
            "files": [],
        }

    files: list[dict[str, Any]] = []
    for name in sorted(os.listdir(target_dir)):
        if not name.lower().endswith(".json"):
            continue
        full = os.path.join(target_dir, name)
        if not os.path.isfile(full):
            continue
        try:
            parsed = parse_stackup_json(path=full)
            files.append({
                "name": name,
                "path": full,
                "totalLayers": parsed["totalLayers"],
                "Lp": parsed["Lp"],
                "Ls": parsed["Ls"],
                "Lgnd": parsed["Lgnd"],
                "total_mm": parsed["thickness"]["total_mm"],
                "cu_mm": parsed["thickness"]["cu_mm"],
                "diel_mm": parsed["thickness"]["diel_mm"],
                "interfaces": parsed["thickness"]["interfaces"],
                "cuMode": parsed["cuMode"],
                "topToBottom": parsed["topToBottom"],
                "counts": parsed["counts"],
            })
        except Exception:  # noqa: BLE001
            # 忽略目录下非叠层结构的其他 JSON
            continue

    config_store.update_config({"stk_xform_json_dir": target_dir})
    return {
        "ok": True,
        "dir": target_dir,
        "exists": True,
        "files": files,
    }


# ==================================================================== PCB 读取与快照
def _extract_dielectric_defaults(phys_layers: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """从源 PCB 物理叠层中提取 Core 和 PrePreg 的默认材料与介电常数。"""
    core_def: dict[str, Any] = {"type": "core", "material": "FR-4", "constant": 4.8}
    pp_def: dict[str, Any] = {"type": "prepreg", "material": "PP-006", "constant": 4.2}
    got_core = False
    got_pp = False
    for row in phys_layers or []:
        if row.get("kind") != "dielectric":
            continue
        dt = row.get("dielectric_type")
        if dt == 1 and not got_core:
            core_def = {
                "type": "core",
                "material": str(row.get("material") or "FR-4"),
                "constant": float(row.get("constant") or 4.8),
            }
            if row.get("loss_tangent") is not None:
                core_def["loss_tangent"] = float(row["loss_tangent"])
            got_core = True
        elif dt == 2 and not got_pp:
            pp_def = {
                "type": "prepreg",
                "material": str(row.get("material") or "PP-006"),
                "constant": float(row.get("constant") or 4.2),
            }
            if row.get("loss_tangent") is not None:
                pp_def["loss_tangent"] = float(row["loss_tangent"])
            got_pp = True
        if got_core and got_pp:
            break
    return core_def, pp_def


def _read_board_copper_snapshot(br) -> dict[str, dict[str, Any]]:
    """一次性快照当前 PCB 所有铜层上的源图元（不含多边形铺出的铜区）。

    返回 dict: internal_layer_name -> {
        "polygons": [...], "cutouts": [...], "regions": [...],
        "fills": [...], "arcs": [...], "tracks": [...], "texts": [...],
        "counts": {...}, "fingerprint": "md5hex"
    }
    """
    all_items, per = br.read_copper_all(kinds="")
    inv = 1.0 / (per or 10000.0)

    # 读取多边形全部关键属性（必须用 filter="" 才能匹配整板多边形，filter="All" 会返回 0）
    poly_query_props = (
        "Name,Net,Layer,PourOver,RemoveDead,RemoveNarrowNecks,RemoveIslandsByArea,"
        "NeckWidthThreshold,IslandAreaThreshold,PolyHatchStyle,MinTrack,TrackSize,"
        "Grid,ArcApproximation,ArcPourMode,AvoidObsticles,ClipAcuteCorners,"
        "MitreCorners,UseOctagons,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
    )
    poly_props_by_key: dict[tuple[Any, ...], dict[str, str]] = {}
    poly_props_by_bl: dict[tuple[Any, ...], dict[str, str]] = {}
    q = br.tool("obj_query", {
        "object_type": "ePolyObject",
        "filter": "",
        "properties": poly_query_props,
        "scope": "active_doc",
        "limit": 5000,
    }) or {}
    for o in q.get("objects") or []:
        lay = str(o.get("Layer") or "")
        net = str(o.get("Net") or "")
        bl = round(float(o.get("BoundsLeft") or 0.0), 1)
        bb = round(float(o.get("BoundsBottom") or 0.0), 1)
        br_ = round(float(o.get("BoundsRight") or 0.0), 1)
        bt = round(float(o.get("BoundsTop") or 0.0), 1)
        rec = {
            "name": str(o.get("Name") or ""),
            "PourOver": str(o.get("PourOver") or ""),
            "RemoveDead": str(o.get("RemoveDead") or ""),
            "RemoveNarrowNecks": str(o.get("RemoveNarrowNecks") or ""),
            "RemoveIslandsByArea": str(o.get("RemoveIslandsByArea") or ""),
            "NeckWidthThreshold": str(o.get("NeckWidthThreshold") or ""),
            "IslandAreaThreshold": str(o.get("IslandAreaThreshold") or ""),
            "PolyHatchStyle": str(o.get("PolyHatchStyle") or ""),
            "MinTrack": str(o.get("MinTrack") or ""),
            "TrackSize": str(o.get("TrackSize") or ""),
            "Grid": str(o.get("Grid") or ""),
            "ArcApproximation": str(o.get("ArcApproximation") or ""),
            "ArcPourMode": str(o.get("ArcPourMode") or ""),
            "AvoidObsticles": str(o.get("AvoidObsticles") or ""),
            "ClipAcuteCorners": str(o.get("ClipAcuteCorners") or ""),
            "MitreCorners": str(o.get("MitreCorners") or ""),
            "UseOctagons": str(o.get("UseOctagons") or ""),
        }
        poly_props_by_key[(lay, net, bl, bb, br_, bt)] = rec
        poly_props_by_bl[(lay, net, bl, bb)] = rec

    by_layer: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: {
            "polygons": [],
            "cutouts": [],
            "regions": [],
            "fills": [],
            "arcs": [],
            "tracks": [],
            "texts": [],
        }
    )

    for item in all_items:
        lay = str(item.get("layer") or "")
        if not lay:
            continue
        # 跳过封装内部图元（如有）
        if item.get("comp"):
            continue
        k = str(item.get("k") or "")
        bucket = by_layer[lay]

        if k == "polygon":
            raw_pts = item.get("pts") or []
            if len(raw_pts) < 3:
                continue
            pts = [[round(p[0] * inv, 4), round(p[1] * inv, 4)] for p in raw_pts]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            net = str(item.get("net") or "")
            key6 = (lay, net, round(min(xs), 1), round(min(ys), 1),
                    round(max(xs), 1), round(max(ys), 1))
            key4 = (lay, net, round(min(xs), 1), round(min(ys), 1))
            extra = poly_props_by_key.get(key6) or poly_props_by_bl.get(key4) or {}
            pour_over_val = extra.get("PourOver") or ("1" if item.get("pour_over", True) else "0")
            remove_dead_val = str(extra.get("RemoveDead") or "false").lower() == "true"
            poly_props = {
                pk: pv for pk, pv in extra.items()
                if pk != "name" and pv != ""
            }
            poly_props["PourOver"] = pour_over_val
            poly_props["RemoveDead"] = "true" if remove_dead_val else "false"
            bucket["polygons"].append({
                "pts": pts,
                "net": net,
                "name": str(item.get("name") or extra.get("name") or ""),
                "pour_over": pour_over_val,
                "remove_dead": remove_dead_val,
                "hatch_style": extra.get("PolyHatchStyle") or "5",
                "props": poly_props,
                "bbox": [round(min(xs), 4), round(min(ys), 4),
                         round(max(xs), 4), round(max(ys), 4)],
            })
        elif k == "region":
            # 跳过多边形铺出的铜皮（in_polygon=True 且 copper=True 且 kind=0）
            if item.get("in_polygon") or (
                item.get("copper") and not item.get("cutout") and int(item.get("kind") or 0) == 0
                and item.get("pour")
            ):
                continue
            raw_pts = item.get("pts") or []
            if len(raw_pts) < 3:
                continue
            pts = [[round(p[0] * inv, 4), round(p[1] * inv, 4)] for p in raw_pts]
            kind_i = int(item.get("kind") or 0)
            is_cutout = bool(item.get("cutout")) or (kind_i == 1)
            if is_cutout:
                bucket["cutouts"].append({
                    "pts": pts,
                    "kind": kind_i,
                    "keepout": bool(item.get("keepout")),
                })
            elif not item.get("in_polygon"):
                # 独立铜区（非铺铜产物）
                bucket["regions"].append({
                    "pts": pts,
                    "net": str(item.get("net") or ""),
                    "keepout": bool(item.get("keepout")),
                })
        elif k == "fill":
            v = item.get("v") or []
            if len(v) < 4:
                continue
            bucket["fills"].append({
                "x1": round(v[0] * inv, 4),
                "y1": round(v[1] * inv, 4),
                "x2": round(v[2] * inv, 4),
                "y2": round(v[3] * inv, 4),
                "rotation": float(v[4]) if len(v) >= 5 else 0.0,
                "net": str(item.get("net") or ""),
                "keepout": bool(item.get("keepout")),
            })
        elif k == "arc":
            v = item.get("v") or []
            if len(v) < 6:
                continue
            bucket["arcs"].append({
                "x_center": round(v[0] * inv, 4),
                "y_center": round(v[1] * inv, 4),
                "radius": round(v[2] * inv, 4),
                "start_angle": float(v[3]),
                "end_angle": float(v[4]),
                "width": round(v[5] * inv, 4),
                "net": str(item.get("net") or ""),
                "keepout": bool(item.get("keepout")),
            })
        elif k == "track":
            v = item.get("v") or []
            if len(v) < 5:
                continue
            bucket["tracks"].append({
                "x1": round(v[0] * inv, 4),
                "y1": round(v[1] * inv, 4),
                "x2": round(v[2] * inv, 4),
                "y2": round(v[3] * inv, 4),
                "width": round(v[4] * inv, 4),
                "net": str(item.get("net") or ""),
                "keepout": bool(item.get("keepout")),
            })

    # 为每个层计算几何指纹（忽略层名与多边形名称，只看净几何+网络）
    result: dict[str, dict[str, Any]] = {}
    for lay, b in by_layer.items():
        sigs: list[str] = []
        for p in b["polygons"]:
            sigs.append("P:" + json.dumps([
                p["net"], p["pour_over"], p["remove_dead"], p["hatch_style"], p["pts"]
            ], separators=(",", ":")))
        for c in b["cutouts"]:
            sigs.append("C:" + json.dumps([c["kind"], c["pts"]], separators=(",", ":")))
        for r in b["regions"]:
            sigs.append("R:" + json.dumps([r["net"], r["pts"]], separators=(",", ":")))
        for f in b["fills"]:
            sigs.append("F:" + json.dumps([f["net"], f["x1"], f["y1"], f["x2"], f["y2"], f["rotation"]], separators=(",", ":")))
        for a in b["arcs"]:
            sigs.append("A:" + json.dumps([a["net"], a["x_center"], a["y_center"], a["radius"], a["start_angle"], a["end_angle"], a["width"]], separators=(",", ":")))
        for t in b["tracks"]:
            sigs.append("T:" + json.dumps([t["net"], t["x1"], t["y1"], t["x2"], t["y2"], t["width"]], separators=(",", ":")))
        sigs.sort()
        fp = hashlib.md5("\n".join(sigs).encode("utf-8")).hexdigest()[:12]
        counts = {
            "polygon": len(b["polygons"]),
            "cutout": len(b["cutouts"]),
            "region": len(b["regions"]),
            "fill": len(b["fills"]),
            "arc": len(b["arcs"]),
            "track": len(b["tracks"]),
            "total": (len(b["polygons"]) + len(b["cutouts"]) + len(b["regions"])
                      + len(b["fills"]) + len(b["arcs"]) + len(b["tracks"])),
        }
        result[lay] = {**b, "counts": counts, "fingerprint": fp}
    return result


def _empty_layer_snapshot() -> dict[str, Any]:
    return {
        "polygons": [], "cutouts": [], "regions": [],
        "fills": [], "arcs": [], "tracks": [], "texts": [],
        "counts": {"polygon": 0, "cutout": 0, "region": 0,
                   "fill": 0, "arc": 0, "track": 0, "total": 0},
        "fingerprint": hashlib.md5(b"").hexdigest()[:12],
    }


def _read_buried_vias_summary(br, src_inner_internals: list[str]) -> dict[str, Any]:
    """读取所有非通孔的盲埋孔统计。"""
    vias_reply = br.tool("pcb_get_vias", {"limit": 10000}) or {}
    vlist = vias_reply.get("vias") or vias_reply.get("items") or []
    spans: Counter = Counter()
    buried_vias: list[dict[str, Any]] = []
    for v in vlist:
        lo = str(v.get("low_layer") or v.get("start_layer") or "TopLayer")
        hi = str(v.get("high_layer") or v.get("stop_layer") or "BottomLayer")
        if lo != "TopLayer" or hi != "BottomLayer":
            spans[(lo, hi)] += 1
            buried_vias.append({
                "x": v.get("x"),
                "y": v.get("y"),
                "size": v.get("size"),
                "hole_size": v.get("hole_size"),
                "net": v.get("net") or "",
                "low_layer": lo,
                "high_layer": hi,
            })
    first_inner = src_inner_internals[0] if src_inner_internals else ""
    last_inner = src_inner_internals[-1] if src_inner_internals else ""
    full_inner_count = spans.get((first_inner, last_inner), 0) if first_inner and last_inner else 0
    return {
        "totalVias": len(vlist),
        "buriedCount": len(buried_vias),
        "fullInnerBuriedCount": full_inner_count,
        "spans": [
            {"lowLayer": k[0], "highLayer": k[1], "count": cnt}
            for k, cnt in spans.most_common()
        ],
        "firstInner": first_inner,
        "lastInner": last_inner,
    }


# ==================================================================== 映射规划
def _build_mapping_plan(
    pcb_layers: list[dict[str, Any]],
    src_stack: dict[str, Any],
    tgt_stack: dict[str, Any],
    snapshots: dict[str, dict[str, Any]],
    custom_mapping: dict[str, str] | None = None,
    force_redraw_all: bool = False,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """计算目标叠层每一层的来源层映射与执行动作。

    返回 (plan_rows, warnings, errors)
    """
    warnings: list[str] = []
    errors: list[str] = []

    src_json_layers = src_stack["layers"]
    tgt_json_layers = tgt_stack["layers"]
    n_pcb = len(pcb_layers)
    n_src = len(src_json_layers)
    n_tgt = len(tgt_json_layers)

    if n_pcb != n_src:
        errors.append(
            f"源 PCB 铜层数（{n_pcb} 层）与源叠层 JSON（{n_src} 层）不一致，请确认选择了匹配的源叠层 JSON。"
        )

    # 将源 PCB 各层与源 JSON 各层按 Top-to-Bottom 一一绑定
    src_bound: list[dict[str, Any]] = []
    src_by_label: dict[str, dict[str, Any]] = {}
    src_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    src_by_internal: dict[str, dict[str, Any]] = {}

    for i in range(min(n_pcb, n_src)):
        pl = pcb_layers[i]
        jl = src_json_layers[i]
        iname = _internal_layer_name(int(pl["layer_id"]))
        inferred = _infer_type_from_layer_name(pl["name"], i + 1, n_pcb)
        if inferred and inferred != jl["type"]:
            warnings.append(
                f"第 {i + 1} 层校验提醒：PCB 层名「{pl['name']}」推断类型为 {inferred}，"
                f"但源 JSON 对应类型为 {jl['type']}（{jl['label']}）。"
            )
        snap = snapshots.get(iname) or _empty_layer_snapshot()
        rec = {
            "order": i + 1,
            "pcbName": pl["name"],
            "internal": iname,
            "layerId": int(pl["layer_id"]),
            "type": jl["type"],
            "label": jl["label"],
            "cu_oz": jl["cu_oz"],
            "cu_um": jl["cu_um"],
            "counts": snap["counts"],
            "fingerprint": snap["fingerprint"],
        }
        src_bound.append(rec)
        src_by_internal[iname] = rec
        if jl["label"] not in src_by_label:
            src_by_label[jl["label"]] = rec
        src_by_type[jl["type"]].append(rec)

    # 预测 `pcb_make_layer_stack` 之后每个目标位置对应的内部层槽位：
    # 顶层=TopLayer，底层=BottomLayer，前 min(n_pcb-2, n_tgt-2) 个内层按序复用源 PCB 对应内层槽位，
    # 超出的新增内层使用空槽位（无旧图元）。
    src_inner_recs = src_bound[1:-1] if len(src_bound) >= 2 else []
    tgt_names = _compute_layer_names(
        [l["type"] for l in tgt_json_layers],
        src_top_name=pcb_layers[0]["name"] if pcb_layers else "top",
        src_bot_name=pcb_layers[-1]["name"] if pcb_layers else "Bot",
    )

    custom = custom_mapping or {}
    type_counter: Counter = Counter()
    plan_rows: list[dict[str, Any]] = []

    for idx, tl in enumerate(tgt_json_layers):
        order = idx + 1
        t = tl["type"]
        lbl = tl["label"]
        t_idx = type_counter[t]
        type_counter[t] += 1

        chosen: dict[str, Any] | None = None
        reason = ""

        # 0) 用户手动覆写
        override_key = str(order)
        if override_key in custom:
            ov = str(custom[override_key] or "").strip()
            if ov == "__EMPTY__":
                chosen = None
                reason = "用户指定为空层"
            elif ov in src_by_internal:
                chosen = src_by_internal[ov]
                reason = "用户手动指定"

        # 1) 自动匹配规则
        if override_key not in custom:
            if idx == 0 and src_bound and src_bound[0]["type"] == t:
                chosen = src_bound[0]
                reason = "顶层直接对应"
            elif idx == n_tgt - 1 and src_bound and src_bound[-1]["type"] == t:
                chosen = src_bound[-1]
                reason = "底层直接对应"
            elif lbl in src_by_label and src_by_label[lbl]["type"] == t:
                chosen = src_by_label[lbl]
                reason = f"标签精确匹配 ({lbl})"
            elif src_by_type.get(t):
                pool = src_by_type[t]
                chosen = pool[t_idx % len(pool)]
                reason = f"同类型模板克隆 ({t} #{t_idx + 1})"
            else:
                chosen = None
                reason = f"源 PCB 无 {t} 类型层（将留空）"
                warnings.append(f"目标第 {order} 层「{tgt_names[idx]}」（类型 {t}）在源 PCB 中没有同类型模板层，将留空。")

        # 判断此目标层槽位在 stackup 修改前是否已存在，以及现有内容指纹是否与目标来源一致
        if idx == 0:
            existing_slot = src_bound[0] if src_bound else None
            is_new_layer = False
        elif idx == n_tgt - 1:
            existing_slot = src_bound[-1] if src_bound else None
            is_new_layer = False
        else:
            inner_idx = idx - 1
            if inner_idx < len(src_inner_recs):
                existing_slot = src_inner_recs[inner_idx]
                is_new_layer = False
            else:
                existing_slot = None
                is_new_layer = True

        if chosen is None:
            action = "empty"
        elif is_new_layer:
            action = "new_draw"
        elif (
            not force_redraw_all
            and existing_slot is not None
            and existing_slot["fingerprint"] == chosen["fingerprint"]
        ):
            action = "keep"
        else:
            action = "redraw"

        plan_rows.append({
            "order": order,
            "targetName": tgt_names[idx],
            "type": t,
            "label": lbl,
            "color": tl["color"],
            "cu_oz": tl["cu_oz"],
            "cu_um": tl["cu_um"],
            "cu_mil": tl["cu_mil"],
            "gapAfter_um": tl["gap_after_um"],
            "gapAfter_mil": tl["gap_after_mil"],
            "gapDielType": tl["gap_diel_type"],
            "srcOrder": chosen["order"] if chosen else None,
            "srcName": chosen["pcbName"] if chosen else "",
            "srcInternal": chosen["internal"] if chosen else "__EMPTY__",
            "srcLabel": chosen["label"] if chosen else "",
            "srcCounts": chosen["counts"] if chosen else _empty_layer_snapshot()["counts"],
            "matchReason": reason,
            "action": action,
            "isNewLayer": is_new_layer,
        })

    return plan_rows, warnings, errors


def _default_output_path(src_pcb_path: str, tgt_stack: dict[str, Any]) -> str:
    folder = os.path.dirname(os.path.abspath(src_pcb_path))
    src_stem = os.path.splitext(os.path.basename(src_pcb_path))[0]
    tgt_stem = _safe_filename_stem(tgt_stack.get("name") or f"{tgt_stack['totalLayers']}L")
    return os.path.join(folder, f"{src_stem}_{tgt_stem}.PcbDoc")


# ==================================================================== 对外 API：预览
def preview(
    src_json_path: str = "",
    tgt_json_path: str = "",
    src_json_data: dict[str, Any] | str | None = None,
    tgt_json_data: dict[str, Any] | str | None = None,
    out_path: str = "",
    custom_mapping: dict[str, str] | None = None,
    force_redraw_all: bool = False,
) -> dict[str, Any]:
    """读取当前打开的源 PCB，解析源/目标叠层 JSON，生成完整的改造预览方案。"""
    src_stack = parse_stackup_json(path=src_json_path or None, data=src_json_data)
    tgt_stack = parse_stackup_json(path=tgt_json_path or None, data=tgt_json_data)

    br = bridge_service.get_bridge()
    doc = br.active_document() or {}
    src_pcb_path = str(doc.get("file_path") or "")
    if not src_pcb_path or not src_pcb_path.lower().endswith(".pcbdoc"):
        raise RuntimeError("Altium Designer 当前未打开或未聚焦 .PcbDoc 文件，请先打开源 PCB。")

    br.claim_document(src_pcb_path)
    stack_reply = br.layer_stackup() or {}
    pcb_layers = sorted(stack_reply.get("layers") or [], key=lambda x: int(x.get("order") or 0))
    if len(pcb_layers) < 2:
        raise RuntimeError("无法读取当前 PCB 的有效铜层叠层信息。")

    phys_reply = br.tool("pcb_physical_stack", {}) or {}
    phys_layers = phys_reply.get("layers") or []
    total_mils = float(phys_reply.get("total_thickness_mils") or 0.0)
    core_def, pp_def = _extract_dielectric_defaults(phys_layers)

    snapshots = _read_board_copper_snapshot(br)
    src_inner_internals = [_internal_layer_name(int(l["layer_id"])) for l in pcb_layers[1:-1]]
    buried = _read_buried_vias_summary(br, src_inner_internals)

    plan_rows, warnings, errors = _build_mapping_plan(
        pcb_layers,
        src_stack,
        tgt_stack,
        snapshots,
        custom_mapping=custom_mapping,
        force_redraw_all=force_redraw_all,
    )

    default_out = _default_output_path(src_pcb_path, tgt_stack)
    final_out = (out_path or "").strip() or default_out
    if _norm_path(final_out) == _norm_path(src_pcb_path):
        errors.append("输出副本路径不能与源 PCB 路径相同！")

    # 汇总预览统计
    action_counts = Counter(r["action"] for r in plan_rows)
    src_layer_options = []
    for i, pl in enumerate(pcb_layers):
        iname = _internal_layer_name(int(pl["layer_id"]))
        jl = src_stack["layers"][i] if i < len(src_stack["layers"]) else {}
        snap = snapshots.get(iname) or _empty_layer_snapshot()
        src_layer_options.append({
            "order": i + 1,
            "pcbName": pl["name"],
            "internal": iname,
            "type": jl.get("type") or _infer_type_from_layer_name(pl["name"], i + 1, len(pcb_layers)),
            "label": jl.get("label") or "",
            "counts": snap["counts"],
        })

    # 记住路径配置
    cfg_patch: dict[str, Any] = {}
    if src_json_path:
        cfg_patch["stk_xform_src_json"] = src_json_path
    if tgt_json_path:
        cfg_patch["stk_xform_tgt_json"] = tgt_json_path
    if cfg_patch:
        config_store.update_config(cfg_patch)

    new_last_inner = f"MidLayer{tgt_stack['totalLayers'] - 2}"
    buried["willAdjust"] = (
        buried["fullInnerBuriedCount"] > 0
        and tgt_stack["totalLayers"] != len(pcb_layers)
    )
    buried["newLastInner"] = new_last_inner

    return {
        "ok": True,
        "srcBoard": {
            "fileName": os.path.basename(src_pcb_path),
            "filePath": src_pcb_path,
            "layerCount": len(pcb_layers),
            "totalThicknessMm": round(total_mils * UM_PER_MIL / 1000.0, 4) if total_mils else None,
            "modified": bool(doc.get("modified")),
            "coreDefault": core_def,
            "prepregDefault": pp_def,
        },
        "srcStack": src_stack,
        "tgtStack": tgt_stack,
        "validation": {
            "ok": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
        },
        "srcLayerOptions": src_layer_options,
        "planRows": plan_rows,
        "summary": {
            "keep": action_counts.get("keep", 0),
            "redraw": action_counts.get("redraw", 0),
            "newDraw": action_counts.get("new_draw", 0),
            "empty": action_counts.get("empty", 0),
            "deltaLayers": tgt_stack["totalLayers"] - len(pcb_layers),
        },
        "buriedVias": buried,
        "defaultOutPath": default_out,
        "outPath": final_out,
    }


# ==================================================================== 绘制与清理底层
def _clear_copper_layer(br, internal_layer: str) -> tuple[int, list[str]]:
    """清空指定内部铜层上的全部可重绘铜皮对象（保留过孔与焊盘）。"""
    ops = [
        {
            "object_type": obj_type,
            "filter": f"Layer={internal_layer}",
            "scope": "active_doc",
        }
        for obj_type in _COPPER_DELETE_TYPES
    ]
    deleted = 0
    errors: list[str] = []
    replies = br.batch_delete(ops)
    for obj_type, r in zip(_COPPER_DELETE_TYPES, replies):
        if isinstance(r, dict):
            deleted += int(r.get("deleted") or r.get("matched") or 0)
            if r.get("delete_error"):
                errors.append(f"{internal_layer}/{obj_type}: {r['delete_error']}")
            elif r.get("error"):
                errors.append(f"{internal_layer}/{obj_type}: {r['error']}")
    return deleted, errors


def _place_cutouts_batch(br, tasks: list[tuple[list[list[float]], str, str]]) -> tuple[int, int]:
    """两步批量放置铺铜挖空（Cutout）：pcb_place_region + obj_modify(Kind=cutout)。"""
    if not tasks:
        return 0, 0
    reg_payloads = [
        {
            "points": [[round(x, 4), round(y, 4)] for x, y in pts],
            "layer": layer,
            "net": "",
            "name": name,
        }
        for pts, layer, name in tasks
    ]
    placed_replies = br.tool_items("pcb_place_region", reg_payloads)
    ok_indices: list[int] = []
    mod_ops: list[dict[str, Any]] = []
    for i, ((_pts, layer, name), r) in enumerate(zip(tasks, placed_replies)):
        if isinstance(r, dict) and (r.get("placed") or r.get("success")):
            ok_indices.append(i)
            mod_ops.append({
                "object_type": "eRegionObject",
                "filter": f"Layer={layer}|Name={name}",
                "set": "Kind=cutout",
                "scope": "active_doc",
            })
    ok_cnt = 0
    if mod_ops:
        mod_replies = br.batch_modify(mod_ops)
        for m in mod_replies:
            if isinstance(m, dict) and (
                int(m.get("matched") or 0) >= 1 or m.get("success") is True
            ):
                ok_cnt += 1
    return ok_cnt, len(tasks) - ok_cnt


def _draw_snapshot_on_layer(
    br,
    snap: dict[str, Any],
    dst_internal: str,
    dst_display_name: str,
    run_tag: str,
) -> dict[str, Any]:
    """将一个快照层的所有源图元完整绘制到目标内部层上。"""
    created = Counter()
    failed = 0
    notes: list[str] = []
    repour_names: list[str] = []

    # 1) Cutouts（先于铺铜放置，重铺时自动避让）
    cutouts = snap.get("cutouts") or []
    if cutouts:
        cut_tasks = [
            (c["pts"], dst_internal, f"SXF_{run_tag}_{dst_internal}_CUT_{i:03d}")
            for i, c in enumerate(cutouts)
        ]
        ok_c, bad_c = _place_cutouts_batch(br, cut_tasks)
        created["cutout"] += ok_c
        failed += bad_c

    # 2) 独立铜区 Region（非 cutout、非铺铜产物）
    regions = snap.get("regions") or []
    if regions:
        reg_tasks = [
            {
                "points": r["pts"],
                "layer": dst_internal,
                "net": r.get("net") or "",
                "name": f"SXF_{run_tag}_{dst_internal}_REG_{i:03d}",
            }
            for i, r in enumerate(regions)
        ]
        r_replies = br.tool_items("pcb_place_region", reg_tasks)
        for rep in r_replies:
            if isinstance(rep, dict) and (rep.get("placed") or rep.get("success")):
                created["region"] += 1
            else:
                failed += 1

    # 3) Tracks
    tracks = snap.get("tracks") or []
    if tracks:
        tr_payload = [
            {
                "x1": t["x1"],
                "y1": t["y1"],
                "x2": t["x2"],
                "y2": t["y2"],
                "width": t["width"],
                "layer": dst_internal,
                "net": t.get("net") or "",
            }
            for t in tracks
        ]
        tr_res = br.tool("pcb_place_tracks", {"tracks": tr_payload}) or {}
        created["track"] += int(tr_res.get("placed") or tr_res.get("count") or len(tr_payload))
        failed += int(tr_res.get("failed") or 0)

    # 4) Arcs
    arcs = snap.get("arcs") or []
    if arcs:
        arc_payload = [
            {
                "x_center": a["x_center"],
                "y_center": a["y_center"],
                "radius": a["radius"],
                "start_angle": a["start_angle"],
                "end_angle": a["end_angle"],
                "width": a["width"],
                "layer": dst_internal,
                "net": a.get("net") or "",
            }
            for a in arcs
        ]
        arc_res = br.tool("pcb_place_arcs", {"arcs": arc_payload}) or {}
        placed = int(arc_res.get("placed") or 0)
        bad = int(arc_res.get("failed") or 0)
        created["arc"] += placed
        failed += bad
        if bad:
            notes.append(f"arc 失败 {bad}")

    # 5) Fills
    fills = snap.get("fills") or []
    if fills:
        fill_tasks = [
            {
                "x1": f["x1"],
                "y1": f["y1"],
                "x2": f["x2"],
                "y2": f["y2"],
                "layer": dst_internal,
                "net_name": f.get("net") or "",
            }
            for f in fills
        ]
        f_replies = br.tool_items("pcb_place_fill", fill_tasks)
        for rep in f_replies:
            if isinstance(rep, dict) and (rep.get("placed") or rep.get("success")):
                created["fill"] += 1
            else:
                failed += 1

    # 6) Polygons（pour=False 放置 -> 按唯一 Name 批量还原源多边形全部属性 -> 末尾统一重铺）
    polygons = snap.get("polygons") or []
    if polygons:
        poly_tasks: list[dict[str, Any]] = []
        poly_meta: list[tuple[str, dict[str, str]]] = []
        safe_lay = re.sub(r"[^A-Za-z0-9_]+", "_", dst_display_name or dst_internal)
        for i, p in enumerate(polygons):
            net = p.get("net") or ""
            safe_net = re.sub(r"[^A-Za-z0-9_]+", "_", net) if net else "NONET"
            pname = f"{safe_lay}_{safe_net}_{i + 1:02d}"
            pour_over_str = str(p.get("pour_over", "1"))
            remove_dead = bool(p.get("remove_dead", False))
            props = dict(p.get("props") or {})
            props["PourOver"] = pour_over_str
            props["RemoveDead"] = "true" if remove_dead else "false"
            poly_tasks.append({
                "points": p["pts"],
                "net": net,
                "layer": dst_internal,
                "name": pname,
                "pour_over": pour_over_str != "0",
                "remove_dead": remove_dead,
                "pour": False,
            })
            poly_meta.append((pname, props))

        p_replies = br.tool_items("pcb_place_polygon", poly_tasks)
        mod_ops: list[dict[str, Any]] = []
        mod_names: list[str] = []
        for (pname, props), rep in zip(poly_meta, p_replies):
            if isinstance(rep, dict) and rep.get("placed"):
                created["polygon"] += 1
                repour_names.append(pname)
                set_parts = [f"{pk}={pv}" for pk, pv in props.items() if pv != ""]
                mod_ops.append({
                    "object_type": "ePolyObject",
                    "scope": "active_doc",
                    "filter": f"Layer={dst_internal}|Name={pname}",
                    "set": "|".join(set_parts),
                })
                mod_names.append(pname)
            else:
                failed += 1
                notes.append(f"polygon {pname} 失败: {str(rep)[:100]}")

        if mod_ops:
            m_replies = br.batch_modify(mod_ops)
            for pname, mr in zip(mod_names, m_replies):
                matched = int((mr or {}).get("matched") or 0)
                if not isinstance(mr, dict) or mr.get("success") is False or matched < 1:
                    failed += 1
                    notes.append(f"polygon {pname} 属性还原未命中: {str(mr)[:120]}")

    return {
        "created": dict(created),
        "failed": failed,
        "repourNames": repour_names,
        "notes": notes,
    }


def _adjust_buried_vias_span(br, first_inner: str, old_last_inner: str, new_last_inner: str) -> dict[str, Any]:
    """将跨越 (first_inner, old_last_inner) 的全内层盲埋孔调整为 (first_inner, new_last_inner)。

    Altium 的 obj_modify 无法直接改过孔的起止层，因此采用实测验证过的
    `pcb_get_vias → 精确坐标删除 → pcb_place_vias(新起止层)` 两步替换。
    """
    if not first_inner or not old_last_inner or not new_last_inner or old_last_inner == new_last_inner:
        return {"matched": 0, "updated": 0, "skipped": True}

    vias = (br.tool("pcb_get_vias", {"limit": 10000}) or {}).get("vias") or []
    targets = [
        v for v in vias
        if str(v.get("low_layer") or "") == first_inner
        and str(v.get("high_layer") or "") == old_last_inner
    ]
    if not targets:
        return {"matched": 0, "updated": 0}

    del_ops = [
        {
            "object_type": "eViaObject",
            "scope": "active_doc",
            "filter": (
                f"X={float(v['x']):.4f}"
                f"|Y={float(v['y']):.4f}"
                f"|HoleSize={float(v['hole_size']):.4f}"
            ),
        }
        for v in targets
    ]
    drep = br.batch_delete(del_ops)
    deleted = sum(int(r.get("deleted") or r.get("matched") or 0) for r in drep if isinstance(r, dict))

    place_payload = [
        {
            "x": float(v["x"]),
            "y": float(v["y"]),
            "size": float(v["size"]),
            "hole_size": float(v["hole_size"]),
            "net": str(v.get("net") or ""),
            "low_layer": first_inner,
            "high_layer": new_last_inner,
        }
        for v in targets
    ]
    prep = br.tool("pcb_place_vias", {"vias": place_payload}) or {}
    placed = int(prep.get("placed") or 0)
    return {
        "matched": len(targets),
        "deleted": deleted,
        "updated": placed,
        "failed": int(prep.get("failed") or 0),
    }


def _build_wanted_stack(
    plan_rows: list[dict[str, Any]],
    core_def: dict[str, Any],
    pp_def: dict[str, Any],
) -> list[dict[str, Any]]:
    """生成 `pcb_make_layer_stack` 所需的 Top-to-Bottom 铜层+介质交替列表。"""
    wanted: list[dict[str, Any]] = []
    diel_idx = 0
    for idx, row in enumerate(plan_rows):
        wanted.append({
            "kind": "copper",
            "name": row["targetName"],
            "thickness_mils": round(float(row["cu_mil"]), 4),
            "plane": False,
        })
        if idx < len(plan_rows) - 1:
            diel_idx += 1
            base = core_def if (idx % 2 == 0) else pp_def
            d_entry: dict[str, Any] = {
                "kind": "dielectric",
                "name": f"Dielectric {diel_idx}",
                "thickness_mils": round(float(row["gapAfter_mil"]), 4),
                "type": base["type"],
                "material": base["material"],
                "constant": base["constant"],
            }
            if "loss_tangent" in base:
                d_entry["loss_tangent"] = base["loss_tangent"]
            wanted.append(d_entry)
    return wanted


def _save_close_reopen(br, file_path: str) -> None:
    """保存、关闭再重新打开指定 PCB，使 Altium 重新向新增铜层注册全部过孔。"""
    br.tool("app_save_document", {"file_path": file_path})
    br.tool("app_close_document", {"file_path": file_path, "discard_changes": False})
    time.sleep(0.6)
    br.tool("app_set_active_document", {"file_path": file_path})
    br.claim_document(file_path, max_claim_age=0.0)


# ==================================================================== 对外 API：执行
def execute(
    src_json_path: str = "",
    tgt_json_path: str = "",
    src_json_data: dict[str, Any] | str | None = None,
    tgt_json_data: dict[str, Any] | str | None = None,
    out_path: str = "",
    custom_mapping: dict[str, str] | None = None,
    adjust_buried_vias: bool = True,
    repour: bool = True,
    force_redraw_all: bool = False,
    overwrite: bool = True,
) -> dict[str, Any]:
    """执行完整的 PCB 叠层改造流水线（始终在复制件上操作，绝不改动源 PCB）。"""
    t0 = time.time()
    log: list[str] = []
    run_tag = time.strftime("%H%M%S")

    # 1. 解析源/目标 JSON
    src_stack = parse_stackup_json(path=src_json_path or None, data=src_json_data)
    tgt_stack = parse_stackup_json(path=tgt_json_path or None, data=tgt_json_data)
    log.append(
        f"① 解析 JSON 完成：源 {src_stack['name']}（{src_stack['totalLayers']} 层，"
        f"{src_stack['thickness']['total_mm']} mm） → 目标 {tgt_stack['name']}（"
        f"{tgt_stack['totalLayers']} 层，{tgt_stack['thickness']['total_mm']} mm）"
    )

    # 2. 连接 AD 并校验当前源 PCB
    br = bridge_service.get_bridge()
    doc = br.active_document() or {}
    src_pcb_path = str(doc.get("file_path") or "")
    if not src_pcb_path or not src_pcb_path.lower().endswith(".pcbdoc"):
        raise RuntimeError("Altium Designer 当前未打开或未聚焦 .PcbDoc 文件，请先打开源 PCB。")
    br.claim_document(src_pcb_path)

    stack_reply = br.layer_stackup() or {}
    pcb_layers = sorted(stack_reply.get("layers") or [], key=lambda x: int(x.get("order") or 0))
    if len(pcb_layers) != src_stack["totalLayers"]:
        raise ValueError(
            f"源 PCB 铜层数（{len(pcb_layers)} 层）与源叠层 JSON（{src_stack['totalLayers']} 层）不一致！"
        )

    phys_reply = br.tool("pcb_physical_stack", {}) or {}
    core_def, pp_def = _extract_dielectric_defaults(phys_reply.get("layers") or [])

    # 确定复制件输出路径
    target_out = (out_path or "").strip() or _default_output_path(src_pcb_path, tgt_stack)
    if not target_out.lower().endswith(".pcbdoc"):
        target_out += ".PcbDoc"
    target_out = os.path.abspath(target_out)
    if not overwrite and os.path.exists(target_out):
        base, ext = os.path.splitext(target_out)
        target_out = f"{base}_{time.strftime('%Y%m%d_%H%M%S')}{ext}"
    if _norm_path(target_out) == _norm_path(src_pcb_path):
        raise ValueError("安全拦截：输出副本路径不能与源 PCB 路径相同！")

    # 检查目标文件是否已在 AD 中打开（pcb_save_copy_as 会拒绝覆盖已打开文档）
    open_docs = (br.tool("app_list_documents", {}) or {}).get("documents") or []
    for od in open_docs:
        if _norm_path(str(od.get("file_path") or "")) == _norm_path(target_out):
            raise RuntimeError(
                f"目标文件已在 Altium Designer 中打开，请先关闭后再执行，或更换输出文件名：{target_out}"
            )

    # 3. 内存快照源 PCB 所有铜皮图元 & 盲埋孔
    log.append(f"② 正在读取源 PCB（{os.path.basename(src_pcb_path)}）各层铜皮快照 …")
    snapshots = _read_board_copper_snapshot(br)
    src_inner_internals = [_internal_layer_name(int(l["layer_id"])) for l in pcb_layers[1:-1]]
    buried_info = _read_buried_vias_summary(br, src_inner_internals)

    plan_rows, warnings, errors = _build_mapping_plan(
        pcb_layers,
        src_stack,
        tgt_stack,
        snapshots,
        custom_mapping=custom_mapping,
        force_redraw_all=force_redraw_all,
    )
    if errors:
        raise ValueError("；".join(errors))
    for w in warnings:
        log.append(f"   ⚠ {w}")

    total_snap_prims = sum(s["counts"]["total"] for s in snapshots.values())
    log.append(f"   快照完成：{len(pcb_layers)} 个铜层，共 {total_snap_prims} 个源图元，盲埋孔 {buried_info['buriedCount']} 个")

    # 记录改造前每个内部槽位当前所持有图元的指纹（用于改造后判断是否可原地保留）
    slot_fp_before: dict[str, str] = {
        _internal_layer_name(int(pl["layer_id"])): (
            (snapshots.get(_internal_layer_name(int(pl["layer_id"]))) or _empty_layer_snapshot())["fingerprint"]
        )
        for pl in pcb_layers
    }

    # 4. 拷贝源 PCB 并打开复制件
    log.append(f"③ 拷贝源 PCB → {target_out}")
    copy_res = br.tool("pcb_save_copy_as", {
        "target_path": target_out,
        "source_path": src_pcb_path,
        "backup": True,
    }) or {}
    if not os.path.isfile(target_out):
        raise RuntimeError(f"拷贝 PCB 失败：{copy_res}")

    open_res = br.tool("app_set_active_document", {"file_path": target_out}) or {}
    if isinstance(open_res, dict) and open_res.get("success") is False:
        raise RuntimeError(f"打开复制件失败：{open_res}")
    br.claim_document(target_out, max_claim_age=0.0)

    # 二次核对当前焦点文档确实是复制件，绝不是源 PCB！
    active_now = br.active_document() or {}
    active_path = str(active_now.get("file_path") or "")
    if _norm_path(active_path) != _norm_path(target_out):
        raise RuntimeError(
            f"安全拦截：当前激活文档为 {active_path}，与预期复制件 {target_out} 不一致，已中止操作！"
        )
    log.append(f"   已打开并锁定复制件：{os.path.basename(target_out)}（源 PCB 未受任何修改）")

    # 5. 若层数缩减，先处理将被删除的尾层盲埋孔与旧铜皮
    n_src = len(pcb_layers)
    n_tgt = tgt_stack["totalLayers"]
    pre_dirty = False
    if n_tgt < n_src:
        drop_count = n_src - n_tgt
        drop_internals = src_inner_internals[-drop_count:]
        new_last_inner = src_inner_internals[n_tgt - 3] if n_tgt >= 3 else ""
        if adjust_buried_vias and buried_info["fullInnerBuriedCount"] > 0 and new_last_inner:
            adj = _adjust_buried_vias_span(
                br, buried_info["firstInner"], buried_info["lastInner"], new_last_inner
            )
            log.append(
                f"④ 缩层前调整盲埋孔：{buried_info['firstInner']}..{buried_info['lastInner']} → "
                f"{buried_info['firstInner']}..{new_last_inner}（更新 {adj['updated']} 个）"
            )
            pre_dirty = True
        for din in drop_internals:
            del_cnt, del_errs = _clear_copper_layer(br, din)
            log.append(f"   清空待删层 {din}：删除 {del_cnt} 个对象")
            for de in del_errs:
                log.append(f"   ⚠ {de}")
            slot_fp_before.pop(din, None)
            pre_dirty = True

    # pcb_make_layer_stack 要求文档处于已保存状态
    if pre_dirty or active_now.get("modified"):
        br.tool("app_save_document", {"file_path": target_out})

    # 6. 修改叠层结构（铜层数、层名、逐层铜厚、逐段介质厚度与材料 + LSM 同步）
    wanted_stack = _build_wanted_stack(plan_rows, core_def, pp_def)
    log.append(f"④ 正在应用新叠层结构（{n_src} 层 → {n_tgt} 层，含铜厚/介质与 LSM 同步）…")
    mk_res = br.tool("pcb_make_layer_stack", {
        "layers": wanted_stack,
        "dry_run": False,
        "board_path": target_out,
    }) or {}
    if not mk_res.get("done"):
        raise RuntimeError(
            f"修改叠层失败：{mk_res.get('reason') or mk_res.get('failed') or mk_res.get('mismatches') or mk_res}"
        )
    log.append(f"   叠层结构修改成功（mismatches=0，已同步 Layer Stack Manager）")

    # 若新增了铜层，保存→关闭→重开，让 Altium 向新层注册全部现有过孔
    if n_tgt > n_src:
        log.append(f"   新增了 {n_tgt - n_src} 个铜层，执行保存→重开以向新层注册过孔 …")
        _save_close_reopen(br, target_out)

    # 读回改造后的真实叠层（获取每个目标层的真实内部层名）
    new_stack_reply = br.layer_stackup() or {}
    new_pcb_layers = sorted(new_stack_reply.get("layers") or [], key=lambda x: int(x.get("order") or 0))
    if len(new_pcb_layers) != n_tgt:
        raise RuntimeError(f"叠层回读异常：预期 {n_tgt} 层，实测 {len(new_pcb_layers)} 层")
    new_inner_internals = [_internal_layer_name(int(l["layer_id"])) for l in new_pcb_layers[1:-1]]

    # 7. 若层数增加且勾选延伸盲埋孔，将跨内层盲埋孔延伸至新最底层内层
    buried_adj_summary = None
    if n_tgt > n_src and adjust_buried_vias and buried_info["fullInnerBuriedCount"] > 0 and new_inner_internals:
        new_last = new_inner_internals[-1]
        buried_adj_summary = _adjust_buried_vias_span(
            br, buried_info["firstInner"], buried_info["lastInner"], new_last
        )
        log.append(
            f"⑤ 延伸跨内层盲埋孔：{buried_info['firstInner']}..{buried_info['lastInner']} → "
            f"{buried_info['firstInner']}..{new_last}（更新 {buried_adj_summary['updated']} 个）"
        )

    # 8. 逐层清理并绘制目标元素
    log.append("⑥ 正在按目标叠层逐层绘制/更新元素 …")
    layer_reports: list[dict[str, Any]] = []
    all_repour_names: list[str] = []
    total_created = Counter()
    total_deleted = 0
    total_failed = 0
    kept_layers = 0
    drawn_layers = 0

    for idx, row in enumerate(plan_rows):
        npl = new_pcb_layers[idx]
        dst_internal = _internal_layer_name(int(npl["layer_id"]))
        dst_name = npl["name"]
        src_internal = row["srcInternal"]

        if src_internal == "__EMPTY__" or not src_internal:
            del_cnt, del_errs = _clear_copper_layer(br, dst_internal)
            total_deleted += del_cnt
            layer_reports.append({
                "order": row["order"],
                "targetName": dst_name,
                "internal": dst_internal,
                "action": "empty",
                "deleted": del_cnt,
                "created": {},
                "failed": 0,
            })
            log.append(f"   [{row['order']:2d}] {dst_name:8s} ({dst_internal:11s})：留空（清理 {del_cnt}）")
            continue

        snap = snapshots.get(src_internal) or _empty_layer_snapshot()
        prev_fp = slot_fp_before.get(dst_internal)

        # 如果该内部槽位本来就存在且几何指纹完全一致，原地保留
        if (not force_redraw_all) and (prev_fp is not None) and (prev_fp == snap["fingerprint"]):
            kept_layers += 1
            layer_reports.append({
                "order": row["order"],
                "targetName": dst_name,
                "internal": dst_internal,
                "srcName": row["srcName"],
                "action": "keep",
                "deleted": 0,
                "created": {},
                "failed": 0,
            })
            log.append(
                f"   [{row['order']:2d}] {dst_name:8s} ({dst_internal:11s}) ← {row['srcName']:6s}：原地保留（几何一致）"
            )
            continue

        # 否则清空目标槽位并完整重绘
        del_cnt = 0
        if prev_fp is not None:
            del_cnt, del_errs = _clear_copper_layer(br, dst_internal)
            total_deleted += del_cnt
            for de in del_errs:
                log.append(f"      ⚠ 清理告警 {de}")

        draw_res = _draw_snapshot_on_layer(br, snap, dst_internal, dst_name, run_tag)
        drawn_layers += 1
        for k, v in draw_res["created"].items():
            total_created[k] += v
        total_failed += draw_res["failed"]
        all_repour_names.extend(draw_res["repourNames"])
        c = draw_res["created"]
        c_desc = ", ".join(f"{k}:{v}" for k, v in c.items() if v) or "无图元"
        log.append(
            f"   [{row['order']:2d}] {dst_name:8s} ({dst_internal:11s}) ← {row['srcName']:6s}："
            f"清 {del_cnt} / 绘 [{c_desc}]"
            + (f"（失败 {draw_res['failed']}）" if draw_res["failed"] else "")
        )
        for nt in draw_res["notes"]:
            log.append(f"      ⚠ {nt}")

        layer_reports.append({
            "order": row["order"],
            "targetName": dst_name,
            "internal": dst_internal,
            "srcName": row["srcName"],
            "action": "new_draw" if prev_fp is None else "redraw",
            "deleted": del_cnt,
            "created": c,
            "failed": draw_res["failed"],
        })

    # 9. 重铺多边形 + 刷新 + 保存
    if repour:
        if all_repour_names:
            log.append(f"⑦ 正在重铺 {len(all_repour_names)} 个新绘/更新的多边形 …")
            br.tool("pcb_repour_polygons", {"names": all_repour_names, "timeout": 300})
        else:
            log.append("⑦ 无需重铺多边形（全部铜层原地保留）")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:  # noqa: BLE001
        pass

    save_res = br.tool("app_save_document", {"file_path": target_out}) or {}
    log.append(f"⑧ 已保存目标 PCB：{target_out}")

    # 10. 最终回读复核
    final_phys = br.tool("pcb_physical_stack", {}) or {}
    final_stats = br.tool("pcb_get_board_statistics", {}) or {}
    final_polys = (br.tool("pcb_get_polygons", {}) or {}).get("polygons") or []
    unpoured = sum(1 for p in final_polys if not p.get("poured"))
    final_thick_mm = round(float(final_phys.get("total_thickness_mils") or 0.0) * UM_PER_MIL / 1000.0, 4)

    elapsed = round(time.time() - t0, 1)
    log.append(
        f"✅ 改造完成（耗时 {elapsed}s）：{final_stats.get('layer_count', n_tgt)} 层，"
        f"实测总板厚 {final_thick_mm} mm（含阻焊/丝印），"
        f"保留 {kept_layers} 层 / 重绘 {drawn_layers} 层，"
        f"多边形 {len(final_polys)} 个（未铺铜 {unpoured} 个）"
        + (f"，失败项 {total_failed}" if total_failed else "")
    )

    return {
        "ok": True,
        "srcPcbPath": src_pcb_path,
        "outPcbPath": target_out,
        "elapsedSec": elapsed,
        "keptLayers": kept_layers,
        "drawnLayers": drawn_layers,
        "totalDeleted": total_deleted,
        "totalCreated": dict(total_created),
        "totalFailed": total_failed,
        "buriedViasAdjusted": buried_adj_summary,
        "saved": bool(save_res.get("saved", True)),
        "verification": {
            "layerCount": int(final_stats.get("layer_count") or n_tgt),
            "totalThicknessMm": final_thick_mm,
            "polygonCount": len(final_polys),
            "unpouredPolygons": unpoured,
            "fillCount": int(final_stats.get("fill_count") or 0),
            "viaCount": int(final_stats.get("via_count") or 0),
        },
        "layerReports": layer_reports,
        "log": log,
    }

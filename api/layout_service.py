"""Board layout view: HTML outline is always shown; scan refreshes placements."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from . import bridge_service
from .outline_html import load_outline_html

DEFAULT_OUTLINE = Path(
    r"E:/BaiduSync/BaiduSyncdisk/Obsidian/AI_obsidian/30_HTML/"
    r"VPDB_A4_板框外形/VPDB_A4_板框外形记录.html"
)
S = 0.0254


def _bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _normalise(points, width, height, flip_y=False):
    """Scale an HTML outline (0..w, 0..h) onto the board's actual size."""
    if not points:
        return []
    x1, y1, x2, y2 = _bbox(points)
    ow, oh = max(x2 - x1, 1e-6), max(y2 - y1, 1e-6)
    sx, sy = width / ow, height / oh
    out = []
    for x, y in points:
        ny = (y - y1) * sy
        if flip_y:
            ny = height - ny
        out.append([round((x - x1) * sx, 3), round(ny, 3)])
    return out


def _default_state() -> dict[str, Any]:
    outline = []
    try:
        outline = load_outline_html(DEFAULT_OUTLINE)
    except Exception:  # noqa: BLE001
        pass
    if outline:
        x1, y1, x2, y2 = _bbox(outline)
        width, height = round(x2 - x1, 3), round(y2 - y1, 3)
        outline = _normalise(outline, width, height, flip_y=True)
    else:
        width = height = 100.0
    return {
        "scanned": False,
        "board_name": DEFAULT_OUTLINE.stem,
        "board_path": "",
        "width": width,
        "height": height,
        "outline": outline,
        "components": [],
        "component_count": 0,
        "lines": [f"默认板框：{DEFAULT_OUTLINE.name}（{len(outline)} 点）"] if outline else [],
    }


LAYOUT: dict[str, Any] = _default_state()


def layout() -> dict[str, Any]:
    return LAYOUT


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _mm(v: Any) -> float:
    return round(_f(v) * S, 3)


def scan(x_min: float | None = None, x_max: float | None = None) -> dict[str, Any]:
    global LAYOUT
    br = bridge_service.get_bridge()
    doc = br.active_document(max_age=1.5)
    if doc.get("_raw"):
        raise RuntimeError(str(doc["_raw"]))
    path = str(doc.get("file_path") or "")

    outline_raw = br.tool("pcb_get_board_outline", {}) or {}
    if outline_raw.get("_raw"):
        raise RuntimeError(str(outline_raw["_raw"]))
    verts = [(float(v["x"]), float(v["y"])) for v in outline_raw.get("vertices") or []
             if isinstance(v, dict) and v.get("x") is not None]
    if verts:
        left = min(x for x, _ in verts)
        right = max(x for x, _ in verts)
        bottom = min(y for _, y in verts)
        top = max(y for _, y in verts)
    else:
        left = bottom = 0.0
        right = top = 100.0 / S

    width = round((right - left) * S, 3)
    height = round((top - bottom) * S, 3)

    # X 窗口默认取板框范围。以前写死 168~318 mm（某块板的绝对坐标），
    # 换了板子位置/尺寸，TopOverlay 与安装孔会被整批过滤掉。
    if x_min is None:
        x_min = round(left * S - 2.0, 3)
    if x_max is None:
        x_max = round(right * S + 2.0, 3)

    # 合并器件与通孔焊盘查询为单次批量 IPC；通孔焊盘加 Layer=MultiLayer 索引过滤，
    # 跳过数千个表贴 SMD 焊盘的反射开销。
    q_replies = br.tool_items("obj_query", [
        {
            "object_type": "eComponentObject",
            "properties": "Name,X,Y,Layer,Rotation,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc",
            "limit": 3000,
        },
        {
            "object_type": "ePadObject",
            "properties": "Name,Layer,X,Y,HoleSize",
            "filter": "Layer=MultiLayer|HoleSize>0",
            "scope": "active_doc",
            "limit": 2000,
        },
    ])
    comps_res = q_replies[0] if len(q_replies) > 0 else {}
    mres = q_replies[1] if len(q_replies) > 1 else {}
    if comps_res.get("_raw"):
        raise RuntimeError(str(comps_res["_raw"]))
    if mres.get("_raw"):
        raise RuntimeError(str(mres["_raw"]))

    components = []
    busbar_parts = 0
    for c in comps_res.get("objects") or []:
        name = str(c.get("Name") or "")
        if not name:
            continue
        is_busbar = bool(re.fullmatch(r"Copper(?:[2-9]|1[01])", name))
        if is_busbar:
            busbar_parts += 1
        cx = _f(c.get("X"))
        cy = _f(c.get("Y"))
        if not (left - 20 <= cx <= right + 20 and bottom - 20 <= cy <= top + 20):
            continue
        try:
            box = [round((_f(c.get("BoundsLeft")) - left) * S, 3),
                   round((_f(c.get("BoundsBottom")) - bottom) * S, 3),
                   round((_f(c.get("BoundsRight")) - left) * S, 3),
                   round((_f(c.get("BoundsTop")) - bottom) * S, 3)]
        except (TypeError, ValueError):
            box = None
        components.append({
            "designator": name,
            "comment": "",
            "footprint": "",
            "layer": str(c.get("Layer") or ""),
            "x": round((cx - left) * S, 3),
            "y": round((cy - bottom) * S, 3),
            "rotation": round(_f(c.get("Rotation")), 3),
            "bbox": box,
            "is_busbar": is_busbar,
        })

    overlay = []
    ov_items, per = br.read_copper_all("track,arc", layer="TopOverlay", page_size=10000)
    for it in ov_items:
        if str(it.get("comp") or "").strip():
            continue  # footprint-embedded silkscreen is not a board overlay
        v = it.get("v") or []
        if len(v) < 4:
            continue
        kind = str(it.get("k") or "")
        if kind == "arc":
            cx_mil, cy_mil, r_mil = v[0] / per, v[1] / per, v[2] / per
            a1, a2 = float(v[3]), float(v[4])
            cx_abs = cx_mil * S
            if not (x_min - 2.0 <= cx_abs <= x_max):
                continue
            span = (a2 - a1) % 360.0
            if span <= 1e-6:
                span = 360.0
            steps = max(8, int(abs(span) / 4.0))
            pts = []
            for i in range(steps + 1):
                ang = math.radians(a1 + span * i / steps)
                pts.append([
                    round((cx_mil + r_mil * math.cos(ang) - left) * S, 3),
                    round((cy_mil + r_mil * math.sin(ang) - bottom) * S, 3),
                ])
            overlay.append({
                "type": "polyline", "points": pts,
                "width": round((v[5] / per if len(v) > 5 else 4.0) * S, 3),
            })
            continue
        x1 = (v[0] / per - left) * S
        y1 = (v[1] / per - bottom) * S
        x2 = (v[2] / per - left) * S
        y2 = (v[3] / per - bottom) * S
        cx_abs = ((v[0] + v[2]) / 2.0 / per) * S
        if not (x_min - 2.0 <= cx_abs <= x_max):
            continue
        overlay.append({
            "type": "line",
            "x1": round(x1, 3), "y1": round(y1, 3),
            "x2": round(x2, 3), "y2": round(y2, 3),
            "width": round((v[4] / per if len(v) > 4 else 4.0) * S, 3),
        })

    mounts = []
    for m in mres.get("objects") or []:
        mx_abs = float(m.get("X") or 0) * S
        mx = (float(m.get("X") or 0) - left) * S
        my = (float(m.get("Y") or 0) - bottom) * S
        if not (x_min - 2.0 <= mx_abs <= x_max):
            continue
        hole = float(m.get("HoleSize") or 0) * S
        mounts.append({
            "name": str(m.get("Name") or ""),
            "layer": str(m.get("Layer") or ""),
            "x": round(mx, 3), "y": round(my, 3),
            "hole": round(hole, 3),
            "outer": round(hole * 1.8, 3),
        })

    copper_bars = _copper_bars(components)
    busbars = _busbar_frames(overlay)
    group_counts = _detect_group_frames(overlay, copper_bars)
    qc_blocks, qc_block_counts = _tag_qc_blocks(components)
    mount_group_counts = _label_between_mounts(mounts, overlay)
    driver_blocks, driver_block_counts = _tag_driver_blocks(components)
    # 板框：优先用导入/校正过的 outline；没有就直接用 PCB 里的板框顶点。
    pcb_outline = [[round((x - left) * S, 3), round((y - bottom) * S, 3)]
                   for x, y in verts]
    outline = _normalise(LAYOUT.get("outline") or [], width, height) or pcb_outline
    LAYOUT = {
        "scanned": True,
        "board_name": str(doc.get("file_name") or "PCB"),
        "board_path": path,
        "width": width,
        "height": height,
        "outline": outline,
        "components": components,
        "component_count": len(components),
        "busbar_component_count": busbar_parts,
        "overlay": overlay,
        "overlay_count": len(overlay),
        "mounts": mounts,
        "mount_count": len(mounts),
        "mount_group_counts": mount_group_counts,
        "busbars": busbars,
        "busbar_count": len(busbars),
        "copper_bars": copper_bars,
        "copper_bar_count": len(copper_bars),
        "qc_blocks": qc_blocks,
        "qc_block_counts": qc_block_counts,
        "driver_blocks": driver_blocks,
        "driver_block_counts": driver_block_counts,
        "group_counts": group_counts,
        "lines": [f"板框：{len(outline)} 点，{width:.1f} × {height:.1f} mm",
                  f"器件：{len(components)} 个",
                  f"TopOverlay：{len(overlay)} 段（X {x_min:g}~{x_max:g} mm）",
                  f"安装孔：{len(mounts)} 个（X {x_min:g}~{x_max:g} mm）",
                  ("组外形：" + "、".join(f"{k}({v} 段)" for k, v in sorted(
                      group_counts.items(), key=lambda kv: int(kv[0][1:])))
                   if group_counts else "组外形：未识别到")],
    }
    return LAYOUT


def _copper_bars(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair top/bottom busbar parts by X; both share the same X/Y projection."""
    parts = [c for c in components if c.get("is_busbar")]
    tops = sorted([c for c in parts if c.get("layer") == "TopLayer"],
                  key=lambda c: c["x"])
    bots = sorted([c for c in parts if c.get("layer") == "BottomLayer"],
                  key=lambda c: c["x"])
    bars = []
    used = set()
    for top in tops:
        best = None
        for bot in bots:
            if id(bot) in used:
                continue
            if best is None or abs(bot["x"] - top["x"]) < abs(best["x"] - top["x"]):
                best = bot
        if best is None:
            continue
        used.add(id(best))
        top["x"] = best["x"] = round((top["x"] + best["x"]) / 2, 3)
        top["y"] = best["y"] = round((top["y"] + best["y"]) / 2, 3)
        bars.append({
            "name": "",
            "x": top["x"], "y": top["y"],
            "top_designator": top["designator"],
            "bottom_designator": best["designator"],
        })
    bars.sort(key=lambda b: b["x"])
    for i, bar in enumerate(bars, 1):
        bar["name"] = f"铜条{i}"
    names = {bar["top_designator"]: bar["name"] for bar in bars}
    names.update({bar["bottom_designator"]: bar["name"] for bar in bars})
    for c in parts:
        c["bar_name"] = names.get(c["designator"], "")
    return bars


def _label_between_mounts(mounts: list[dict[str, Any]],
                          overlay: list[dict[str, Any]]) -> dict[str, int]:
    """Tag inter-core mounting holes using both X-gap and Y-band of adjacent core frames."""
    for m in mounts:
        m.pop("between", None)
        m.pop("pack", None)

    def main_box(group: str) -> tuple[float, float, float, float] | None:
        best_w = 0.0
        xs: list[float] = []
        ys: list[float] = []
        for o in overlay:
            if o.get("group") != group or o.get("points"):
                continue
            x1 = float(o.get("x1", 0))
            x2 = float(o.get("x2", 0))
            y1 = float(o.get("y1", 0))
            y2 = float(o.get("y2", 0))
            width = abs(x2 - x1)
            height = abs(y2 - y1)
            if height > 0.15 or not (10.0 <= width <= 22.0):
                continue
            y_mid = (y1 + y2) / 2.0
            if not (14.0 <= y_mid <= 35.0):
                continue
            if width > best_w + 0.5:
                best_w = width
                xs = [min(x1, x2), max(x1, x2)]
                ys = [min(y1, y2), max(y1, y2)]
            elif abs(width - best_w) <= 0.5:
                xs.extend([min(x1, x2), max(x1, x2)])
                ys.extend([min(y1, y2), max(y1, y2)])
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)

    counts: dict[str, int] = {}
    for a, b, label, pack in (("组3", "组4", "组3/组4", "G_B"), ("组5", "组6", "组5/组6", "G_C")):
        ba = main_box(a)
        bb = main_box(b)
        if not ba or not bb:
            continue
        x_lo, x_hi = ba[2], bb[0]
        y_lo, y_hi = min(ba[1], bb[1]), max(ba[3], bb[3])
        if x_lo > x_hi:
            x_lo, x_hi = x_hi, x_lo
        n = 0
        for m in mounts:
            if (x_lo - 0.5) <= float(m["x"]) <= (x_hi + 0.5) and y_lo <= float(m["y"]) <= y_hi:
                m["between"] = label
                m["pack"] = pack
                n += 1
        counts[label] = n
    return counts


def _detect_group_frames(overlay: list[dict[str, Any]],
                         copper_bars: list[dict[str, Any]]) -> dict[str, int]:
    """Auto-tag core frames (组1..组8) directly from TopOverlay geometry, independent of busbar count."""
    counts: dict[str, int] = {}

    def bbox(o):
        if o.get("points"):
            xs = [q[0] for q in o["points"]]
            ys = [q[1] for q in o["points"]]
        else:
            xs = [o.get("x1", 0), o.get("x2", 0)]
            ys = [o.get("y1", 0), o.get("y2", 0)]
        return min(xs), min(ys), max(xs), max(ys)

    for o in overlay:
        o.pop("group", None)

    # 1. Detect individual core-frame X-spans from paired top/bottom horizontal edges
    #    (length 10..22 mm, y in 14..35 mm, width ~0.1016 or ~0.0762 mm).
    raw_h: list[tuple[float, float, float]] = []
    for o in overlay:
        if o.get("busbar") or o.get("points"):
            continue
        w = float(o.get("width") or 0)
        if not any(abs(w - tw) <= 0.01 for tw in (0.1016, 0.0762)):
            continue
        x1, y1, x2, y2 = bbox(o)
        # 水平边判据只看「长度 8~30mm」，不再限制绝对 Y：
        # 曾经写死 14.0 <= y1 <= 35.0（某块板的坐标），换个板子（磁芯框在 y 6~22mm）
        # 就整批被过滤掉，表现为「扫描出来什么都没有 / 组1~组8 全空」。
        if (y2 - y1) <= 0.15 and 8.0 <= (x2 - x1) <= 30.0:
            raw_h.append((x1, x2, (y1 + y2) / 2.0))

    raw_h.sort(key=lambda t: t[0])
    clusters: list[dict[str, Any]] = []
    for a, b, y in raw_h:
        if clusters and a <= clusters[-1]["x2"] - 1.0:
            c = clusters[-1]
            c["x1"] = min(c["x1"], a)
            c["x2"] = max(c["x2"], b)
            c["ys"].append(y)
        else:
            clusters.append({"x1": a, "x2": b, "ys": [y]})

    # Keep clusters that actually form a rectangular frame (top & bottom edges separated >= 10 mm)
    frames: list[tuple[float, float, float, float]] = []
    for c in clusters:
        y_min, y_max = min(c["ys"]), max(c["ys"])
        if y_max - y_min >= 8.0:
            frames.append((c["x1"], y_min, c["x2"], y_max))

    if len(frames) >= 2:
        frame_y_min = min(f[1] for f in frames)
        for o in overlay:
            if o.get("busbar"):
                continue
            w = float(o.get("width") or 0)
            if not any(abs(w - tw) <= 0.01 for tw in (0.1016, 0.0762)):
                continue
            x1, y1, x2, y2 = bbox(o)
            # Exclude long board-wide silkscreen rails and low-Y lines below core frames
            if y2 < frame_y_min - 2.0:
                continue
            seg_w = x2 - x1
            cx = (x1 + x2) / 2.0

            # Priority 1: strictly inside a frame's X-span (0.15 mm tol)
            hit: int | None = None
            for idx, (gx1, _gy1, gx2, _gy2) in enumerate(frames, 1):
                if gx1 - 0.15 <= x1 and x2 <= gx2 + 0.15:
                    hit = idx
                    break
            # Priority 2: boundary tick/segment within 0.6 mm of nearest frame
            if hit is None:
                best: tuple[float, int] | None = None
                for idx, (gx1, _gy1, gx2, _gy2) in enumerate(frames, 1):
                    if gx1 - 0.6 <= cx <= gx2 + 0.6 and seg_w <= (gx2 - gx1) + 1.5:
                        dist = 0.0 if gx1 <= cx <= gx2 else min(abs(cx - gx1), abs(cx - gx2))
                        if best is None or dist < best[0]:
                            best = (dist, idx)
                if best is not None:
                    hit = best[1]
            if hit is not None:
                label = f"组{hit}"
                o["group"] = label
                counts[label] = counts.get(label, 0) + 1
        return counts

    # Fallback when no standard core frames detected: split gaps between adjacent copper bars
    for gi in range(len(copper_bars) - 1):
        b1 = copper_bars[gi]["x"]
        b2 = copper_bars[gi + 1]["x"]
        split = (b1 + b2) / 2
        left = right = 0
        for o in overlay:
            if o.get("busbar") or o.get("group"):
                continue
            width = float(o.get("width") or 0)
            if not any(abs(width - tw) <= 0.01 for tw in (0.1016, 0.0762)):
                continue
            x1, _y1, x2, _y2 = bbox(o)
            if not (b1 - 0.5 <= x1 and x2 <= b2 + 0.5):
                continue
            cx = (x1 + x2) / 2
            if not (b1 <= cx <= b2):
                continue
            label = f"组{gi * 2 + 1}" if cx < split else f"组{gi * 2 + 2}"
            o["group"] = label
            if cx < split:
                left += 1
            else:
                right += 1
        counts[f"组{gi * 2 + 1}"] = left
        counts[f"组{gi * 2 + 2}"] = right
    return counts

def _designator_parts(designator: str) -> tuple[str, int | None]:
    """Split `C115_U_SR_Cout3` into base `C115` and suffix number 3."""
    d = str(designator or "").upper()
    if "_U_SR_COUT" not in d:
        return "", None
    base, suffix = d.split("_U_SR_COUT", 1)
    try:
        return base, int(suffix)
    except ValueError:
        return base, None


_QC_FAMILY_A = {
    "Q6", "Q9", "R113", "R118",
    "C115", "C116", "C117", "C118", "C127", "C128",
}
_QC_FAMILY_B = {
    "Q7", "Q8", "R115", "R117",
    "C119", "C120", "C121", "C122", "C129", "C130",
}
_DRIVER_BASES = {"C123", "C124", "C125", "C126", "R114", "R116", "U12"}


def _qc_block_for(base: str, suffix: int) -> str | None:
    """Map a QC designator (Top FAMILY_A + Bottom FAMILY_B) and Cout suffix to 组N上/下.

    Each Cout suffix (1..16) is one complete 20-part QC block (10 Top + 10 Bottom):
      - Even suffixes within each 4-suffix pack (rem 1,3: Cout 2/4, 6/8, 10/12, 14/16) -> left group (组1,3,5,7)
      - Odd  suffixes within each 4-suffix pack (rem 0,2: Cout 1/3, 5/7,  9/11, 13/15) -> right group (组2,4,6,8)
      - rem 0,1 -> 下; rem 2,3 -> 上
    """
    if base not in _QC_FAMILY_A and base not in _QC_FAMILY_B:
        return None
    if suffix < 1:
        return None
    pack = (suffix - 1) // 4
    rem = (suffix - 1) % 4
    group = pack * 2 + (1 if rem in (1, 3) else 2)
    side = "下" if rem in (0, 1) else "上"
    return f"组{group}{side}"


def _driver_block_for(suffix: int) -> str:
    """Map a driver Cout suffix to G_A..G_D 上/下."""
    family = ["G_A", "G_B", "G_C", "G_D"][(suffix - 1) // 4]
    side = "下" if (suffix - 1) % 4 in (0, 1) else "上"
    return f"{family}{side}驱动块"


def _tag_qc_blocks(components: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Assign SR MOS/cap/resistor parts to QC blocks by designator only."""
    for c in components:
        c.pop("is_qc", None)
        c.pop("qc_block", None)
        c.pop("qc_group", None)
        c.pop("qc_side", None)

    blocks: dict[str, list[dict[str, Any]]] = {}
    for c in components:
        base, suffix = _designator_parts(c.get("designator"))
        if suffix is None:
            continue
        name = _qc_block_for(base, suffix)
        if not name:
            continue
        c["is_qc"] = True
        c["is_driver"] = False
        c["qc_block"] = name
        c["qc_group"] = int(name[1:-1])
        c["qc_side"] = name[-1]
        blocks.setdefault(name, []).append(c)

    def block_order(name: str) -> tuple[int, int]:
        return int(name[1:-1]), 0 if name.endswith("上") else 1

    summary = []
    counts: dict[str, int] = {}
    for name in sorted(blocks, key=block_order):
        parts = blocks[name]
        xs: list[float] = []
        ys: list[float] = []
        mos = res = caps = 0
        for c in parts:
            box = c.get("bbox") or []
            if len(box) == 4:
                xs += [box[0], box[2]]
                ys += [box[1], box[3]]
            else:
                xs.append(float(c.get("x") or 0))
                ys.append(float(c.get("y") or 0))
            d0 = str(c.get("designator") or "")[:1].upper()
            if d0 == "Q":
                mos += 1
            elif d0 == "R":
                res += 1
            elif d0 == "C":
                caps += 1
        summary.append({
            "name": name,
            "count": len(parts),
            "mos": mos,
            "resistors": res,
            "capacitors": caps,
            "components": [c.get("designator") for c in parts],
            "bbox": [round(min(xs), 3), round(min(ys), 3),
                     round(max(xs), 3), round(max(ys), 3)] if xs else [],
        })
        counts[name] = len(parts)
    return summary, counts


def _tag_driver_blocks(components: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Assign driver devices to G_A..G_D upper/lower blocks by designator only."""
    for c in components:
        if c.get("is_qc"):
            c["is_driver"] = False
            c.pop("driver_block", None)
            continue

    blocks: dict[str, list[dict[str, Any]]] = {}
    for c in components:
        base, suffix = _designator_parts(c.get("designator"))
        if suffix is None or base not in _DRIVER_BASES:
            continue
        name = _driver_block_for(suffix)
        c["is_driver"] = True
        c["driver_block"] = name
        blocks.setdefault(name, []).append(c)

    order = ["G_A上驱动块", "G_A下驱动块", "G_B上驱动块", "G_B下驱动块",
             "G_C上驱动块", "G_C下驱动块", "G_D上驱动块", "G_D下驱动块"]
    summary = []
    counts: dict[str, int] = {}
    for name in order:
        parts = blocks.get(name) or []
        xs: list[float] = []
        ys: list[float] = []
        for c in parts:
            box = c.get("bbox") or []
            if len(box) == 4:
                xs += [box[0], box[2]]
                ys += [box[1], box[3]]
            else:
                xs.append(float(c.get("x") or 0))
                ys.append(float(c.get("y") or 0))
        summary.append({
            "name": name,
            "count": len(parts),
            "bbox": [round(min(xs), 3), round(min(ys), 3),
                     round(max(xs), 3), round(max(ys), 3)] if xs else [],
            "components": [c.get("designator") for c in parts],
        })
        counts[name] = len(parts)
    return summary, counts


def _busbar_frames(overlay: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find closed 0.203 mm TopOverlay loops, labelled B1..B5 left to right."""
    segs = [o for o in overlay
            if o.get("type") == "line"
            and abs(float(o.get("width") or 0) - 0.203) <= 0.01]
    if not segs:
        return []
    parent = list(range(len(segs)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    def key(x: float, y: float) -> tuple[float, float]:
        return round(x, 1), round(y, 1)

    owners: dict[tuple[float, float], int] = {}
    for i, s in enumerate(segs):
        for pt in (key(s["x1"], s["y1"]), key(s["x2"], s["y2"])):
            if pt in owners:
                union(i, owners[pt])
            else:
                owners[pt] = i

    groups: dict[int, list[dict[str, Any]]] = {}
    for i, s in enumerate(segs):
        groups.setdefault(find(i), []).append(s)

    found = []
    for items in groups.values():
        xs = [v for s in items for v in (s["x1"], s["x2"])]
        ys = [v for s in items for v in (s["y1"], s["y2"])]
        x1, x2, y1, y2 = min(xs), max(xs), min(ys), max(ys)
        if x2 - x1 >= 8 and y2 - y1 >= 20:
            found.append(((x1, y1, x2, y2), items))
    found.sort(key=lambda pair: (pair[0][0] + pair[0][2]) / 2)
    out = []
    for i, ((x1, y1, x2, y2), items) in enumerate(found[:5], 1):
        name = f"B{i}"
        for s in items:
            s["busbar"] = name
        out.append({"name": name, "x1": round(x1, 3), "y1": round(y1, 3),
                    "x2": round(x2, 3), "y2": round(y2, 3)})
    return out


GROUP_FILE = Path(__file__).with_name("group_frames.json")


def _load_group_items() -> list[dict[str, Any]]:
    try:
        data = json.loads(GROUP_FILE.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _save_group_items(items: list[dict[str, Any]]) -> None:
    GROUP_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")


GROUP_ITEMS: list[dict[str, Any]] = _load_group_items()


def _geom_key(item: dict[str, Any]) -> tuple:
    if item.get("points"):
        pts = item["points"]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return ("poly", round(min(xs), 1), round(min(ys), 1),
                round(max(xs), 1), round(max(ys), 1))
    return ("line", round(item.get("x1", 0), 2), round(item.get("y1", 0), 2),
            round(item.get("x2", 0), 2), round(item.get("y2", 0), 2))


def _tag_group_items(overlay: list[dict[str, Any]]) -> None:
    keys = {(_geom_key(g), g["group"]): g["group"] for g in GROUP_ITEMS}
    for o in overlay:
        hit = keys.get(_geom_key(o))
        if hit:
            o["group"] = hit


def export_json() -> dict[str, Any]:
    from datetime import datetime

    return {
        "format": "altium-layout-v1",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "data": LAYOUT,
    }


def save_json(folder: str) -> dict[str, Any]:
    import time

    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    path = target / time.strftime("altium-layout-%Y%m%d-%H%M%S.json")
    path.write_text(json.dumps(export_json(), ensure_ascii=False, indent=2), "utf-8")
    return {"ok": True, "path": str(path), "format": "altium-layout-v1"}


def _unwrap_layout_dict(obj: Any) -> dict[str, Any] | None:
    """Extract the inner layout data dict from altium-layout-v1 / preview HTML wrappers."""
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("data"), dict):
        inner = obj["data"]
        if "outline" in inner or "components" in inner or "overlay" in inner:
            return inner
    for key in ("adj", "after", "updated", "new", "target", "modified", "opt", "layout"):
        sub = obj.get(key)
        if isinstance(sub, dict) and ("outline" in sub or "components" in sub or "overlay" in sub):
            return sub
    if "outline" in obj or "components" in obj or "overlay" in obj:
        return obj
    return None


def parse_layout_text(text: str, filename: str = "") -> dict[str, Any]:
    """Parse layout data from either a JSON string or a layout HTML file."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("导入的文件内容为空")

    # 1. Direct JSON
    if raw.startswith("{") or raw.startswith("["):
        try:
            parsed = json.loads(raw)
            unwrapped = _unwrap_layout_dict(parsed)
            if unwrapped is not None:
                return unwrapped
        except json.JSONDecodeError as exc:
            if filename.lower().endswith(".json"):
                raise ValueError(f"JSON 解析失败：{exc}") from exc

    # 2. Embedded JSON inside HTML (<script type="application/json"> or const RAW/DATA/PAYLOAD = {...})
    dec = json.JSONDecoder()
    candidates: list[tuple[int, dict[str, Any]]] = []

    for m in re.finditer(
        r"""<script[^>]*type\s*=\s*['"]application/json['"][^>]*>([\s\S]*?)</script>""",
        raw,
        flags=re.IGNORECASE,
    ):
        try:
            obj = json.loads(m.group(1).strip())
            unwrapped = _unwrap_layout_dict(obj)
            if unwrapped is not None:
                candidates.append((0, unwrapped))
        except Exception:  # noqa: BLE001
            pass

    priority_names = {"RAW": 1, "DATA": 2, "PAYLOAD": 3, "LAYOUT": 4, "LAYOUT_DATA": 5}
    for m in re.finditer(r"(?:const|let|var)\s+(\w+)\s*=\s*\{", raw):
        var_name = m.group(1)
        try:
            obj, _ = dec.raw_decode(raw, m.end() - 1)
        except Exception:  # noqa: BLE001
            continue
        unwrapped = _unwrap_layout_dict(obj)
        if unwrapped is not None:
            prio = priority_names.get(var_name.upper(), 10)
            candidates.append((prio, unwrapped))

    if candidates:
        candidates.sort(key=lambda x: x[0])
        return candidates[0][1]

    raise ValueError(
        "未能从文件中解析出有效布局数据（需要包含 altium-layout-v1 JSON 或内嵌 RAW/DATA/PAYLOAD 布局对象的 HTML）"
    )


def import_layout_content(
    payload: Any = None,
    text: str | None = None,
    path: str | None = None,
    filename: str = "",
) -> dict[str, Any]:
    """Import layout from a JSON dict, raw JSON/HTML text, or local file path."""
    source_name = filename
    if path:
        fp = Path(path)
        if not fp.is_file():
            raise ValueError(f"文件不存在：{path}")
        source_name = fp.name
        text = fp.read_text("utf-8", errors="replace")

    if text is not None:
        parsed = parse_layout_text(text, source_name)
        return import_json(parsed, source_name=source_name)

    return import_json(payload, source_name=source_name)


def import_json(payload: Any, source_name: str = "") -> dict[str, Any]:
    global LAYOUT
    data = _unwrap_layout_dict(payload) if isinstance(payload, dict) else payload
    if not isinstance(data, dict):
        raise ValueError("JSON 内容不是布局数据对象")
    outline = data.get("outline") or []
    if not isinstance(outline, list) or len(outline) < 3:
        raise ValueError("JSON 里没有有效板框（outline 至少 3 点）")
    components = data.get("components") or []
    if not isinstance(components, list):
        raise ValueError("JSON 里 components 不是数组")
    components = [dict(c) for c in components if isinstance(c, dict)]
    overlay = [dict(o) for o in (data.get("overlay") or []) if isinstance(o, dict)]
    mounts = [dict(m) for m in (data.get("mounts") or []) if isinstance(m, dict)]
    copper_bars = data.get("copper_bars") or []
    group_counts = _detect_group_frames(overlay, copper_bars) if overlay else (data.get("group_counts") or {})
    mount_group_counts = (
        _label_between_mounts(mounts, overlay)
        if (mounts and overlay)
        else (data.get("mount_group_counts") or {})
    )
    qc_blocks, qc_block_counts = (
        _tag_qc_blocks(components)
        if components
        else (data.get("qc_blocks") or [], data.get("qc_block_counts") or {})
    )
    driver_blocks, driver_block_counts = (
        _tag_driver_blocks(components)
        if components
        else (data.get("driver_blocks") or [], data.get("driver_block_counts") or {})
    )
    LAYOUT = {
        "scanned": bool(data.get("scanned", True)),
        "board_name": str(data.get("board_name") or "imported-layout"),
        "board_path": str(data.get("board_path") or ""),
        "width": float(data.get("width") or 0.0),
        "height": float(data.get("height") or 0.0),
        "outline": [[float(p[0]), float(p[1])] for p in outline],
        "components": components,
        "component_count": int(data.get("component_count") or len(components)),
        "busbar_component_count": int(data.get("busbar_component_count")
                                     or sum(1 for c in components if c.get("is_busbar"))),
        "overlay": overlay,
        "overlay_count": len(overlay),
        "mounts": mounts,
        "mount_count": len(mounts),
        "mount_group_counts": mount_group_counts,
        "busbars": data.get("busbars") or [],
        "busbar_count": int(data.get("busbar_count") or len(data.get("busbars") or [])),
        "copper_bars": copper_bars,
        "copper_bar_count": int(data.get("copper_bar_count") or len(copper_bars)),
        "qc_blocks": qc_blocks,
        "qc_block_counts": qc_block_counts,
        "driver_blocks": driver_blocks,
        "driver_block_counts": driver_block_counts,
        "group_counts": group_counts,
        "imported_source": source_name or str(data.get("board_name") or "imported-layout"),
        "lines": [f"已导入布局：{source_name}" if source_name else "已导入布局文件"]
                 + list(data.get("lines") or []),
    }
    return LAYOUT


def import_outline(path: str) -> dict[str, Any]:
    global LAYOUT
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"文件不存在：{path}")
    points = load_outline_html(p)
    if len(points) < 3:
        raise ValueError("这条 HTML 里没有解析出有效板框")
    width = float(LAYOUT.get("width") or 100.0)
    height = float(LAYOUT.get("height") or 100.0)
    LAYOUT = dict(LAYOUT)
    LAYOUT["outline"] = _normalise(points, width, height, flip_y=True)
    LAYOUT["board_name"] = p.stem
    LAYOUT["lines"] = [f"已导入板框：{p.name}（{len(points)} 点）"]
    return LAYOUT


# ====================================================================
# Layout -> Live Altium PCB diff & apply
# ====================================================================

POS_TOL_MM = 0.02        # 器件/安装孔坐标变化判定容差 (mm)
ROT_TOL_DEG = 0.2        # 器件旋转角变化判定容差 (deg)
OVERLAY_TOL_MM = 0.03    # TopOverlay 线段/圆弧匹配容差 (mm)
ARC_ANG_TOL_DEG = 2.0    # 圆弧起止角度匹配容差 (deg)
MOUNT_MATCH_MM = 15.0    # 安装孔最近邻配对最大距离 (mm)

_LAST_DIFF: dict[str, Any] | None = None


def _canon_line(x1: float, y1: float, x2: float, y2: float) -> tuple[float, float, float, float]:
    if (x1, y1) > (x2, y2):
        return (x2, y2, x1, y1)
    return (x1, y1, x2, y2)


def _fit_arc_from_points(pts: list[list[float]]) -> dict[str, float] | None:
    """Reconstruct exact circle/arc (cx, cy, r, a1, a2) in mm from sampled polyline points."""
    if not pts or len(pts) < 3:
        return None
    p0 = pts[0]
    p_end = pts[-1]
    full = math.hypot(p0[0] - p_end[0], p0[1] - p_end[1]) < 0.01
    if full:
        if len(pts) < 4:
            return None
        pa = pts[0]
        pb = pts[len(pts) // 3]
        pc = pts[(2 * len(pts)) // 3]
    else:
        pa = pts[0]
        pb = pts[len(pts) // 2]
        pc = pts[-1]

    ax, ay = float(pa[0]), float(pa[1])
    bx, by = float(pb[0]), float(pb[1])
    cx, cy = float(pc[0]), float(pc[1])
    den = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(den) < 1e-8:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy)
          + (bx * bx + by * by) * (cy - ay)
          + (cx * cx + cy * cy) * (ay - by)) / den
    uy = ((ax * ax + ay * ay) * (cx - bx)
          + (bx * bx + by * by) * (ax - cx)
          + (cx * cx + cy * cy) * (bx - ax)) / den
    r = math.hypot(ax - ux, ay - uy)
    if r <= 1e-3 or r > 5000.0:
        return None
    err = max(abs(math.hypot(float(pt[0]) - ux, float(pt[1]) - uy) - r) for pt in pts)
    if err > 0.05:
        return None
    if full:
        return {"cx": ux, "cy": uy, "r": r, "a1": 0.0, "a2": 360.0}

    a0 = math.degrees(math.atan2(float(pts[0][1]) - uy, float(pts[0][0]) - ux)) % 360.0
    a1 = math.degrees(math.atan2(float(pts[-1][1]) - uy, float(pts[-1][0]) - ux)) % 360.0
    am = math.degrees(math.atan2(
        float(pts[len(pts) // 2][1]) - uy, float(pts[len(pts) // 2][0]) - ux
    )) % 360.0
    ccw_span = (a1 - a0) % 360.0
    ccw_mid = (am - a0) % 360.0
    if ccw_mid > ccw_span + 1.0:
        a0, a1 = a1, a0
    for cardinal in (0.0, 90.0, 180.0, 270.0, 360.0):
        if abs(a0 - cardinal) <= 0.15:
            a0 = 0.0 if cardinal == 360.0 else cardinal
        if abs(a1 - cardinal) <= 0.15:
            a1 = 0.0 if cardinal == 360.0 else cardinal
    return {"cx": ux, "cy": uy, "r": r, "a1": a0, "a2": a1}


def _ang_diff(a: float, b: float) -> float:
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def _arcs_match(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"]) > OVERLAY_TOL_MM:
        return False
    if abs(a["r"] - b["r"]) > OVERLAY_TOL_MM:
        return False
    if abs(a["width"] - b["width"]) > OVERLAY_TOL_MM:
        return False
    span_a = (a["a2"] - a["a1"]) % 360.0
    span_b = (b["a2"] - b["a1"]) % 360.0
    full_a = span_a < 1.0 or abs(span_a - 360.0) < 1.0 or abs(a["a2"] - a["a1"]) >= 359.0
    full_b = span_b < 1.0 or abs(span_b - 360.0) < 1.0 or abs(b["a2"] - b["a1"]) >= 359.0
    if full_a and full_b:
        return True
    if full_a != full_b:
        return False
    return (_ang_diff(a["a1"], b["a1"]) <= ARC_ANG_TOL_DEG
            and _ang_diff(a["a2"], b["a2"]) <= ARC_ANG_TOL_DEG)


def _lines_match(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        abs(a["x1"] - b["x1"]) <= OVERLAY_TOL_MM
        and abs(a["y1"] - b["y1"]) <= OVERLAY_TOL_MM
        and abs(a["x2"] - b["x2"]) <= OVERLAY_TOL_MM
        and abs(a["y2"] - b["y2"]) <= OVERLAY_TOL_MM
        and abs(a["width"] - b["width"]) <= OVERLAY_TOL_MM
    )


def _parse_imported_overlay(overlay: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split imported layout overlay entries into normalized tracks and arcs (in relative mm)."""
    tracks: list[dict[str, Any]] = []
    arcs: list[dict[str, Any]] = []
    for o in overlay or []:
        if not isinstance(o, dict):
            continue
        w = round(_f(o.get("width"), 0.102), 4)
        if w <= 0.0:
            w = 0.102
        tag = str(o.get("group") or o.get("busbar") or "")
        pts = o.get("points")
        if isinstance(pts, list) and len(pts) >= 2:
            fitted = _fit_arc_from_points(pts)
            if fitted is not None:
                arcs.append({
                    "kind": "arc",
                    "cx": fitted["cx"], "cy": fitted["cy"], "r": fitted["r"],
                    "a1": fitted["a1"], "a2": fitted["a2"],
                    "width": w, "tag": tag,
                })
            else:
                for i in range(len(pts) - 1):
                    x1, y1, x2, y2 = _canon_line(
                        float(pts[i][0]), float(pts[i][1]),
                        float(pts[i + 1][0]), float(pts[i + 1][1]),
                    )
                    if math.hypot(x2 - x1, y2 - y1) > 1e-4:
                        tracks.append({
                            "kind": "track",
                            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                            "width": w, "tag": tag,
                        })
        elif o.get("x1") is not None and o.get("y1") is not None and o.get("x2") is not None and o.get("y2") is not None:
            x1, y1, x2, y2 = _canon_line(
                float(o["x1"]), float(o["y1"]), float(o["x2"]), float(o["y2"])
            )
            if math.hypot(x2 - x1, y2 - y1) > 1e-4:
                tracks.append({
                    "kind": "track",
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                    "width": w, "tag": tag,
                })
    return tracks, arcs


def _overlay_x_window(
    imp_tracks: list[dict[str, Any]],
    imp_arcs: list[dict[str, Any]],
    left_mil: float,
    x_min: float = 168.0,
    x_max: float = 318.0,
) -> tuple[float, float]:
    """Compute the absolute-X window (mm) matching scan()'s TopOverlay scope."""
    xs_abs: list[float] = []
    for t in imp_tracks:
        xs_abs.append(left_mil * S + (t["x1"] + t["x2"]) / 2.0)
    for a in imp_arcs:
        xs_abs.append(left_mil * S + a["cx"])
    lo_def, hi_def = x_min - 2.0, x_max
    if not xs_abs:
        return lo_def, hi_def
    imp_lo, imp_hi = min(xs_abs), max(xs_abs)
    if imp_hi < lo_def or imp_lo > hi_def:
        return imp_lo - 1.0, imp_hi + 1.0
    return min(lo_def, imp_lo - 1.0), max(hi_def, imp_hi + 1.0)


def _read_live_pcb_state(br, imp_tracks: list[dict[str, Any]], imp_arcs: list[dict[str, Any]]) -> dict[str, Any]:
    doc = br.active_document(max_age=1.5)
    if doc.get("_raw"):
        raise RuntimeError(str(doc["_raw"]))
    board_name = str(doc.get("file_name") or "PCB")
    board_path = str(doc.get("file_path") or "")

    outline_raw = br.tool("pcb_get_board_outline", {}) or {}
    if outline_raw.get("_raw"):
        raise RuntimeError(str(outline_raw["_raw"]))
    verts = [
        (float(v["x"]), float(v["y"]))
        for v in outline_raw.get("vertices") or []
        if isinstance(v, dict) and v.get("x") is not None
    ]
    if verts:
        left = min(x for x, _ in verts)
        right = max(x for x, _ in verts)
        bottom = min(y for _, y in verts)
        top = max(y for _, y in verts)
    else:
        left = bottom = 0.0
        right = top = 100.0 / S

    width = round((right - left) * S, 3)
    height = round((top - bottom) * S, 3)

    q_replies = br.tool_items("obj_query", [
        {
            "object_type": "eComponentObject",
            "properties": "Name,X,Y,Layer,Rotation",
            "scope": "active_doc",
            "limit": 5000,
        },
        {
            "object_type": "ePadObject",
            "properties": "Name,Layer,X,Y,HoleSize",
            "filter": "Layer=MultiLayer|InComponent=false|HoleSize>0",
            "scope": "active_doc",
            "limit": 2000,
        },
    ])
    comps_res = q_replies[0] if len(q_replies) > 0 else {}
    mres = q_replies[1] if len(q_replies) > 1 else {}
    if comps_res.get("_raw"):
        raise RuntimeError(str(comps_res["_raw"]))
    if mres.get("_raw"):
        raise RuntimeError(str(mres["_raw"]))

    live_comps: dict[str, dict[str, Any]] = {}
    for c in comps_res.get("objects") or []:
        name = str(c.get("Name") or "")
        if not name:
            continue
        cx_mil = _f(c.get("X"))
        cy_mil = _f(c.get("Y"))
        live_comps[name] = {
            "designator": name,
            "layer": str(c.get("Layer") or ""),
            "x_mil": cx_mil,
            "y_mil": cy_mil,
            "x": round((cx_mil - left) * S, 3),
            "y": round((cy_mil - bottom) * S, 3),
            "rotation": round(_f(c.get("Rotation")), 3),
        }

    x_win_lo, x_win_hi = _overlay_x_window(imp_tracks, imp_arcs, left)

    live_tracks: list[dict[str, Any]] = []
    live_arcs: list[dict[str, Any]] = []
    ov_items, per = br.read_copper_all("track,arc", layer="TopOverlay", page_size=10000)
    for it in ov_items:
        if str(it.get("comp") or "").strip():
            continue
        v = it.get("v") or []
        kind = str(it.get("k") or "")
        if kind == "arc" and len(v) >= 5:
            cx_mil, cy_mil, r_mil = v[0] / per, v[1] / per, v[2] / per
            a1, a2 = float(v[3]), float(v[4])
            w_mil = v[5] / per if len(v) > 5 else 4.0
            cx_abs = cx_mil * S
            if not (x_win_lo <= cx_abs <= x_win_hi):
                continue
            span = (a2 - a1) % 360.0
            if span <= 1e-6:
                span = 360.0
            mid_rad = math.radians(a1 + span * 0.5)
            live_arcs.append({
                "kind": "arc",
                "cx_mil": cx_mil, "cy_mil": cy_mil, "r_mil": r_mil,
                "a1": a1, "a2": a2, "w_mil": w_mil,
                "mid_x_mil": cx_mil + r_mil * math.cos(mid_rad),
                "mid_y_mil": cy_mil + r_mil * math.sin(mid_rad),
                "cx": (cx_mil - left) * S,
                "cy": (cy_mil - bottom) * S,
                "r": r_mil * S,
                "width": w_mil * S,
            })
        elif kind == "track" and len(v) >= 4:
            x1_mil, y1_mil, x2_mil, y2_mil = v[0] / per, v[1] / per, v[2] / per, v[3] / per
            w_mil = v[4] / per if len(v) > 4 else 4.0
            cx_abs = ((x1_mil + x2_mil) / 2.0) * S
            if not (x_win_lo <= cx_abs <= x_win_hi):
                continue
            x1, y1, x2, y2 = _canon_line(
                (x1_mil - left) * S, (y1_mil - bottom) * S,
                (x2_mil - left) * S, (y2_mil - bottom) * S,
            )
            live_tracks.append({
                "kind": "track",
                "x1_mil": x1_mil, "y1_mil": y1_mil,
                "x2_mil": x2_mil, "y2_mil": y2_mil,
                "w_mil": w_mil,
                "mid_x_mil": (x1_mil + x2_mil) / 2.0,
                "mid_y_mil": (y1_mil + y2_mil) / 2.0,
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "width": w_mil * S,
            })

    live_mounts: list[dict[str, Any]] = []
    for m in mres.get("objects") or []:
        mx_mil = _f(m.get("X"))
        my_mil = _f(m.get("Y"))
        mx_abs = mx_mil * S
        if not (x_win_lo <= mx_abs <= x_win_hi):
            continue
        hole = _f(m.get("HoleSize")) * S
        live_mounts.append({
            "name": str(m.get("Name") or ""),
            "layer": str(m.get("Layer") or "MultiLayer"),
            "x_mil": mx_mil, "y_mil": my_mil,
            "x": round((mx_mil - left) * S, 3),
            "y": round((my_mil - bottom) * S, 3),
            "hole": round(hole, 3),
        })

    return {
        "board_name": board_name,
        "board_path": board_path,
        "left": left,
        "bottom": bottom,
        "width": width,
        "height": height,
        "x_window": [round(x_win_lo, 2), round(x_win_hi, 2)],
        "components": live_comps,
        "tracks": live_tracks,
        "arcs": live_arcs,
        "mounts": live_mounts,
    }


def _compute_diff(target_layout: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    left = live["left"]
    bottom = live["bottom"]
    warnings: list[str] = []

    imp_w = _f(target_layout.get("width"))
    imp_h = _f(target_layout.get("height"))
    if imp_w > 0 and imp_h > 0 and (abs(imp_w - live["width"]) > 1.0 or abs(imp_h - live["height"]) > 1.0):
        warnings.append(
            f"板框尺寸差异：导入 {imp_w:.1f}×{imp_h:.1f} mm，当前 PCB {live['width']:.1f}×{live['height']:.1f} mm"
        )
    imp_board = str(target_layout.get("board_name") or "")
    if imp_board and live["board_name"] and imp_board != live["board_name"] and imp_board != "imported-layout":
        warnings.append(f"文档名不同：导入 {imp_board}，当前 PCB {live['board_name']}")

    # 1. Components diff
    imp_comps = [c for c in (target_layout.get("components") or []) if isinstance(c, dict) and c.get("designator")]
    has_real_rot = any(abs(_f(c.get("rotation"))) > 1e-3 for c in imp_comps)
    comp_moves: list[dict[str, Any]] = []
    comp_missing: list[str] = []
    comp_unchanged = 0
    for c in imp_comps:
        desig = str(c["designator"])
        lc = live["components"].get(desig)
        if not lc:
            comp_missing.append(desig)
            continue
        nx = _f(c.get("x"), lc["x"])
        ny = _f(c.get("y"), lc["y"])
        dx = round(nx - lc["x"], 3)
        dy = round(ny - lc["y"], 3)
        target_layer = str(c.get("layer") or lc["layer"])
        layer_changed = bool(target_layer and lc["layer"] and target_layer != lc["layer"])
        target_rot = round(_f(c.get("rotation")), 3) if has_real_rot else lc["rotation"]
        rot_changed = has_real_rot and _ang_diff(target_rot, lc["rotation"]) > ROT_TOL_DEG
        if abs(dx) > POS_TOL_MM or abs(dy) > POS_TOL_MM or layer_changed or rot_changed:
            comp_moves.append({
                "designator": desig,
                "old_layer": lc["layer"],
                "new_layer": target_layer,
                "old_x": lc["x"], "old_y": lc["y"],
                "new_x": round(nx, 3), "new_y": round(ny, 3),
                "dx": dx, "dy": dy,
                "old_rot": lc["rotation"], "new_rot": target_rot,
                "target_x_mil": round(left + nx / S, 4),
                "target_y_mil": round(bottom + ny / S, 4),
                "block": str(c.get("qc_block") or c.get("driver_block") or c.get("bar_name") or ""),
            })
        else:
            comp_unchanged += 1

    # 2. TopOverlay diff (greedy 1-to-1 matching on tracks and arcs)
    imp_tracks, imp_arcs = _parse_imported_overlay(target_layout.get("overlay") or [])

    used_live_t: set[int] = set()
    used_imp_t: set[int] = set()
    for ii, it in enumerate(imp_tracks):
        for li, lt in enumerate(live["tracks"]):
            if li in used_live_t:
                continue
            if _lines_match(it, lt):
                used_live_t.add(li)
                used_imp_t.add(ii)
                break
    del_tracks = [lt for li, lt in enumerate(live["tracks"]) if li not in used_live_t]
    add_tracks = [it for ii, it in enumerate(imp_tracks) if ii not in used_imp_t]

    used_live_a: set[int] = set()
    used_imp_a: set[int] = set()
    for ii, ia in enumerate(imp_arcs):
        for li, la in enumerate(live["arcs"]):
            if li in used_live_a:
                continue
            if _arcs_match(ia, la):
                used_live_a.add(li)
                used_imp_a.add(ii)
                break
    del_arcs = [la for li, la in enumerate(live["arcs"]) if li not in used_live_a]
    add_arcs = [ia for ii, ia in enumerate(imp_arcs) if ii not in used_imp_a]

    # 3. Free mounting holes diff (nearest same-hole matching)
    imp_mounts = [m for m in (target_layout.get("mounts") or []) if isinstance(m, dict)]
    live_mounts = live["mounts"]
    mount_moves: list[dict[str, Any]] = []
    used_lm: set[int] = set()
    used_im: set[int] = set()
    for ii, im in enumerate(imp_mounts):
        ix, iy, ih = _f(im.get("x")), _f(im.get("y")), _f(im.get("hole"))
        for li, lm in enumerate(live_mounts):
            if li in used_lm:
                continue
            if abs(lm["hole"] - ih) <= 0.15 and math.hypot(lm["x"] - ix, lm["y"] - iy) <= POS_TOL_MM:
                used_lm.add(li)
                used_im.add(ii)
                break
    pairs: list[tuple[float, int, int]] = []
    for ii, im in enumerate(imp_mounts):
        if ii in used_im:
            continue
        ix, iy, ih = _f(im.get("x")), _f(im.get("y")), _f(im.get("hole"))
        for li, lm in enumerate(live_mounts):
            if li in used_lm:
                continue
            if abs(lm["hole"] - ih) > 0.15:
                continue
            d = math.hypot(lm["x"] - ix, lm["y"] - iy)
            if d <= MOUNT_MATCH_MM:
                pairs.append((d, li, ii))
    pairs.sort()
    for _d, li, ii in pairs:
        if li in used_lm or ii in used_im:
            continue
        used_lm.add(li)
        used_im.add(ii)
        lm = live_mounts[li]
        im = imp_mounts[ii]
        nx, ny = _f(im.get("x")), _f(im.get("y"))
        mount_moves.append({
            "name": lm["name"],
            "hole": lm["hole"],
            "old_x": lm["x"], "old_y": lm["y"],
            "new_x": round(nx, 3), "new_y": round(ny, 3),
            "dx": round(nx - lm["x"], 3),
            "dy": round(ny - lm["y"], 3),
            "old_x_mil": lm["x_mil"], "old_y_mil": lm["y_mil"],
            "new_x_mil": round(left + nx / S, 4),
            "new_y_mil": round(bottom + ny / S, 4),
            "between": str(im.get("between") or ""),
        })

    preview_del = [
        {"type": "line", "x1": round(t["x1"], 3), "y1": round(t["y1"], 3),
         "x2": round(t["x2"], 3), "y2": round(t["y2"], 3)}
        for t in del_tracks
    ] + [
        {"type": "arc", "cx": round(a["cx"], 3), "cy": round(a["cy"], 3),
         "r": round(a["r"], 3), "a1": round(a["a1"], 2), "a2": round(a["a2"], 2)}
        for a in del_arcs
    ]
    preview_add = [
        {"type": "line", "x1": round(t["x1"], 3), "y1": round(t["y1"], 3),
         "x2": round(t["x2"], 3), "y2": round(t["y2"], 3), "tag": t.get("tag", "")}
        for t in add_tracks
    ] + [
        {"type": "arc", "cx": round(a["cx"], 3), "cy": round(a["cy"], 3),
         "r": round(a["r"], 3), "a1": round(a["a1"], 2), "a2": round(a["a2"], 2),
         "tag": a.get("tag", "")}
        for a in add_arcs
    ]

    summary = {
        "comp_move": len(comp_moves),
        "comp_unchanged": comp_unchanged,
        "comp_missing": len(comp_missing),
        "overlay_del_tracks": len(del_tracks),
        "overlay_del_arcs": len(del_arcs),
        "overlay_add_tracks": len(add_tracks),
        "overlay_add_arcs": len(add_arcs),
        "overlay_unchanged": len(used_live_t) + len(used_live_a),
        "mount_move": len(mount_moves),
    }

    lines = [
        f"比对目标：{target_layout.get('imported_source') or target_layout.get('board_name') or '已导入布局'} ↔ 当前 PCB（{live['board_name']}）",
        f"器件：待移动 {summary['comp_move']} 个，不变 {comp_unchanged} 个"
        + (f"，PCB 未找到 {len(comp_missing)} 个" if comp_missing else ""),
        f"TopOverlay（X {live['x_window'][0]}~{live['x_window'][1]} mm）："
        f"删除 {len(del_tracks)} Track + {len(del_arcs)} Arc，"
        f"新增 {len(add_tracks)} Track + {len(add_arcs)} Arc，不变 {summary['overlay_unchanged']} 段",
        f"自由安装孔：待移动 {len(mount_moves)} 个",
    ]
    for w in warnings:
        lines.append(f"⚠ {w}")

    return {
        "ok": True,
        "board_name": live["board_name"],
        "board_path": live["board_path"],
        "left": left,
        "bottom": bottom,
        "warnings": warnings,
        "summary": summary,
        "comp_moves": comp_moves,
        "comp_missing": comp_missing[:30],
        "del_tracks": del_tracks,
        "del_arcs": del_arcs,
        "add_tracks": add_tracks,
        "add_arcs": add_arcs,
        "mount_moves": mount_moves,
        "preview": {
            "del_overlay": preview_del,
            "add_overlay": preview_add,
            "comp_moves": [
                {"designator": m["designator"], "old_x": m["old_x"], "old_y": m["old_y"],
                 "new_x": m["new_x"], "new_y": m["new_y"], "dx": m["dx"], "dy": m["dy"],
                 "block": m["block"]}
                for m in comp_moves
            ],
            "mount_moves": [
                {"old_x": m["old_x"], "old_y": m["old_y"],
                 "new_x": m["new_x"], "new_y": m["new_y"], "hole": m["hole"]}
                for m in mount_moves
            ],
        },
        "lines": lines,
    }


def _public_diff_response(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "board_name": plan["board_name"],
        "board_path": plan["board_path"],
        "warnings": plan["warnings"],
        "summary": plan["summary"],
        "comp_moves": plan["comp_moves"][:200],
        "comp_missing": plan["comp_missing"],
        "mount_moves": plan["mount_moves"],
        "preview": plan["preview"],
        "lines": plan["lines"],
    }


def diff_pcb() -> dict[str, Any]:
    """Compare currently loaded LAYOUT (imported JSON/HTML) against live Altium PCB."""
    global _LAST_DIFF
    if not LAYOUT or (not LAYOUT.get("components") and not LAYOUT.get("overlay") and not LAYOUT.get("mounts")):
        raise ValueError("当前布局为空，请先导入布局 JSON 或 HTML 文件。")
    br = bridge_service.get_bridge()
    imp_tracks, imp_arcs = _parse_imported_overlay(LAYOUT.get("overlay") or [])
    live = _read_live_pcb_state(br, imp_tracks, imp_arcs)
    plan = _compute_diff(LAYOUT, live)
    _LAST_DIFF = plan
    return _public_diff_response(plan)


def apply_to_pcb(
    apply_components: bool = True,
    apply_overlay: bool = True,
    apply_mounts: bool = True,
) -> dict[str, Any]:
    """Apply imported LAYOUT differences to the active Altium PCB."""
    global _LAST_DIFF
    if not LAYOUT or (not LAYOUT.get("components") and not LAYOUT.get("overlay") and not LAYOUT.get("mounts")):
        raise ValueError("当前布局为空，请先导入布局 JSON 或 HTML 文件。")
    if not (apply_components or apply_overlay or apply_mounts):
        raise ValueError("请至少勾选一项要同步修改的内容。")

    br = bridge_service.get_bridge()
    br.ensure_active_claimed()

    imp_tracks, imp_arcs = _parse_imported_overlay(LAYOUT.get("overlay") or [])
    live = _read_live_pcb_state(br, imp_tracks, imp_arcs)
    plan = _compute_diff(LAYOUT, live)
    left = plan["left"]
    bottom = plan["bottom"]

    lines: list[str] = []
    stats = {
        "comp_moved": 0,
        "comp_failed": 0,
        "overlay_deleted_tracks": 0,
        "overlay_deleted_arcs": 0,
        "overlay_delete_failed": 0,
        "overlay_added_tracks": 0,
        "overlay_added_arcs": 0,
        "overlay_add_failed": 0,
        "mounts_moved": 0,
        "mounts_failed": 0,
    }

    # 1. Move components
    if apply_components and plan["comp_moves"]:
        placements = [
            {
                "designator": m["designator"],
                "x": m["target_x_mil"],
                "y": m["target_y_mil"],
                "rotation": m["new_rot"],
                "layer": m["new_layer"],
            }
            for m in plan["comp_moves"]
        ]
        chunk_size = 80
        for i in range(0, len(placements), chunk_size):
            batch = placements[i:i + chunk_size]
            res = br.tool("pcb_import_placement", {"placements": batch}) or {}
            bad = int(res.get("failed") or 0) + int(res.get("mismatched") or 0)
            ok_cnt = max(0, len(batch) - bad)
            stats["comp_moved"] += ok_cnt
            stats["comp_failed"] += bad
            if bad:
                lines.append(f"⚠ 器件批次 {i // chunk_size + 1} 部分失败：{str(res)[:200]}")
        lines.append(f"器件移动：成功 {stats['comp_moved']} 个，失败 {stats['comp_failed']} 个")

    # 2. Update TopOverlay (delete obsolete tracks/arcs -> place new tracks/arcs)
    if apply_overlay:
        del_ops: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for t in plan["del_tracks"]:
            del_ops.append((t, {
                "object_type": "eTrackObject",
                "scope": "active_doc",
                "filter": (
                    "Layer=TopOverlay|InComponent=false|InPolygon=false"
                    f"|X1={t['x1_mil']:.4f}|Y1={t['y1_mil']:.4f}"
                    f"|X2={t['x2_mil']:.4f}|Y2={t['y2_mil']:.4f}"
                ),
            }))
        for a in plan["del_arcs"]:
            del_ops.append((a, {
                "object_type": "eArcObject",
                "scope": "active_doc",
                "filter": (
                    "Layer=TopOverlay|InComponent=false|InPolygon=false"
                    f"|XCenter={a['cx_mil']:.4f}|YCenter={a['cy_mil']:.4f}|Radius={a['r_mil']:.4f}"
                    f"|StartAngle={a['a1']:.4f}|EndAngle={a['a2']:.4f}"
                ),
            }))

        if del_ops:
            replies = br.batch_delete([op for _, op in del_ops])
            fallback: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for (item, _op), r in zip(del_ops, replies):
                ok = isinstance(r, dict) and (
                    int(r.get("deleted") or 0) >= 1
                    or int(r.get("matched") or 0) >= 1
                    or r.get("success") is True
                )
                if ok:
                    if item["kind"] == "track":
                        stats["overlay_deleted_tracks"] += 1
                    else:
                        stats["overlay_deleted_arcs"] += 1
                else:
                    fallback.append((item, {
                        "x": round(item["mid_x_mil"], 4),
                        "y": round(item["mid_y_mil"], 4),
                        "object_type": item["kind"],
                        "layer": "TopOverlay",
                    }))
            if fallback:
                fb_replies = br.tool_items("pcb_delete_object", [fp for _, fp in fallback])
                for (item, _fp), r in zip(fallback, fb_replies):
                    ok = isinstance(r, dict) and bool(r.get("deleted") or r.get("success"))
                    if ok:
                        if item["kind"] == "track":
                            stats["overlay_deleted_tracks"] += 1
                        else:
                            stats["overlay_deleted_arcs"] += 1
                    else:
                        stats["overlay_delete_failed"] += 1

        if plan["add_tracks"]:
            t_payload = [
                {
                    "x1": round(left + t["x1"] / S, 4),
                    "y1": round(bottom + t["y1"] / S, 4),
                    "x2": round(left + t["x2"] / S, 4),
                    "y2": round(bottom + t["y2"] / S, 4),
                    "width": round(t["width"] / S, 4),
                    "layer": "TopOverlay",
                }
                for t in plan["add_tracks"]
            ]
            r_tr = br.tool("pcb_place_tracks", {"tracks": t_payload}) or {}
            placed = int(r_tr.get("placed") or 0)
            failed_t = int(r_tr.get("failed") or 0)
            if placed == 0 and failed_t == 0 and r_tr.get("success"):
                placed = len(t_payload)
            stats["overlay_added_tracks"] += placed
            stats["overlay_add_failed"] += failed_t

        if plan["add_arcs"]:
            a_payload = [
                {
                    "x_center": round(left + a["cx"] / S, 4),
                    "y_center": round(bottom + a["cy"] / S, 4),
                    "radius": round(a["r"] / S, 4),
                    "start_angle": round(a["a1"], 4),
                    "end_angle": round(a["a2"], 4),
                    "width": round(a["width"] / S, 4),
                    "layer": "TopOverlay",
                    "net": "",
                }
                for a in plan["add_arcs"]
            ]
            r_ar = br.tool("pcb_place_arcs", {"arcs": a_payload}) or {}
            placed = int(r_ar.get("placed") or 0)
            failed_a = int(r_ar.get("failed") or 0)
            if placed == 0 and failed_a == 0 and r_ar.get("success"):
                placed = len(a_payload)
            stats["overlay_added_arcs"] += placed
            stats["overlay_add_failed"] += failed_a

        if del_ops or plan["add_tracks"] or plan["add_arcs"]:
            lines.append(
                f"TopOverlay：删除 {stats['overlay_deleted_tracks']} Track + {stats['overlay_deleted_arcs']} Arc"
                + (f"（失败 {stats['overlay_delete_failed']}）" if stats["overlay_delete_failed"] else "")
                + f"；新增 {stats['overlay_added_tracks']} Track + {stats['overlay_added_arcs']} Arc"
                + (f"（失败 {stats['overlay_add_failed']}）" if stats["overlay_add_failed"] else "")
            )

    # 3. Move free mounting holes
    if apply_mounts and plan["mount_moves"]:
        mod_ops = [
            {
                "object_type": "ePadObject",
                "scope": "active_doc",
                "filter": (
                    "Layer=MultiLayer|InComponent=false"
                    f"|X={m['old_x_mil']:.4f}|Y={m['old_y_mil']:.4f}"
                ),
                "set": f"X={m['new_x_mil']:.4f}|Y={m['new_y_mil']:.4f}",
            }
            for m in plan["mount_moves"]
        ]
        m_replies = br.batch_modify(mod_ops)
        for m, r in zip(plan["mount_moves"], m_replies):
            ok = isinstance(r, dict) and (
                int(r.get("matched") or 0) >= 1 or r.get("success") is True
            )
            if ok:
                stats["mounts_moved"] += 1
            else:
                stats["mounts_failed"] += 1
                lines.append(f"⚠ 安装孔 ({m['old_x']}, {m['old_y']}) 移动失败：{r}")
        lines.append(f"自由安装孔：移动 {stats['mounts_moved']} 个，失败 {stats['mounts_failed']} 个")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:  # noqa: BLE001
        pass

    live_after = _read_live_pcb_state(br, imp_tracks, imp_arcs)
    after_plan = _compute_diff(LAYOUT, live_after)
    _LAST_DIFF = after_plan
    rem = after_plan["summary"]
    lines.append(
        f"✅ 读回复核剩余差异：器件 {rem['comp_move']}，TopOverlay 删 {rem['overlay_del_tracks'] + rem['overlay_del_arcs']} / 增 {rem['overlay_add_tracks'] + rem['overlay_add_arcs']}，安装孔 {rem['mount_move']}"
    )

    return {
        "ok": True,
        "stats": stats,
        "diff": _public_diff_response(after_plan),
        "lines": lines,
    }

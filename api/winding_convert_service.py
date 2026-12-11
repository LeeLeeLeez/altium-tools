"""pcb_winding 流程化转换 —— 后端服务。

当前实现流程第一步：板框调整与清理板框外元素
1. 读取 PCB 中选中的 4 条边界线（2 条竖直线 + 2 条水平线）：
   - 左边界 = 左侧竖直线的 X
   - 右边界 = 右侧竖直线的 X
   - 下边界 = 下侧水平线的 Y
   - 上边界 = 上侧水平线的 Y
2. 预览板框外的所有元素（器件 / 铺铜 / 区域与挖空 / Fill / 过孔 / 独立焊盘 /
   走线与机械层线 / 圆弧 / 独立文本 / 尺寸标注）。
3. 执行板框调整（`pcb_set_board_shape`）并批量删除板框外所有元素（`obj_delete`）。
"""

from __future__ import annotations

import math
import time
import uuid
from typing import Any

from . import bridge_service

MIL_TO_MM = 0.0254
LINE_ALIGN_TOL_MIL = 1.0      # 判定竖直/水平线的坐标容差（mil）
MIN_LINE_LEN_MIL = 1.0        # 忽略极短退化线段（mil）

# 要清理的 PCB 对象类型（按删除先后顺序：先删器件，再删独立图元）
OBJECT_SPECS: list[dict[str, str]] = [
    {"key": "component", "type": "eComponentObject", "label": "器件 (Component)", "base_filter": ""},
    {"key": "polygon",   "type": "polygon",          "label": "铺铜 (Polygon)",   "base_filter": ""},
    {"key": "region",    "type": "eRegionObject",    "label": "区域/挖空 (Region)", "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "fill",      "type": "eFillObject",      "label": "填充 (Fill)",      "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "via",       "type": "eViaObject",       "label": "过孔 (Via)",       "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "pad",       "type": "ePadObject",       "label": "独立焊盘 (Pad)",   "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "track",     "type": "eTrackObject",     "label": "走线/机械层线 (Track)", "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "arc",       "type": "eArcObject",       "label": "圆弧 (Arc)",       "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "text",      "type": "eTextObject",      "label": "独立文本 (Text)",  "base_filter": "InComponent=false|InPolygon=false"},
    {"key": "dimension", "type": "eDimensionObject", "label": "尺寸标注 (Dimension)", "base_filter": ""},
]

VALID_MODES = ("strict", "center", "any_out")


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _mm(v_mil: float) -> float:
    return round(float(v_mil) * MIL_TO_MM, 4)


def _r4(v: float) -> float:
    return round(float(v), 4)


def _fmt_bounds(left: float, bottom: float, right: float, top: float) -> tuple[dict, dict]:
    w = right - left
    h = top - bottom
    b_mil = {
        "left": _r4(left),
        "right": _r4(right),
        "bottom": _r4(bottom),
        "top": _r4(top),
        "width": _r4(w),
        "height": _r4(h),
    }
    b_mm = {
        "left": _mm(left),
        "right": _mm(right),
        "bottom": _mm(bottom),
        "top": _mm(top),
        "width": _mm(w),
        "height": _mm(h),
    }
    return b_mil, b_mm


def _get_current_outline(br) -> tuple[dict | None, dict | None]:
    """读取当前 PCB 板框的包围盒。"""
    try:
        o = br.tool("pcb_get_board_outline", {})
    except Exception:
        return None, None
    verts = o.get("vertices") or o.get("outline") or o.get("points") or []
    xs: list[float] = []
    ys: list[float] = []
    for v in verts:
        if isinstance(v, dict):
            if "x" in v and "y" in v:
                xs.append(_f(v["x"]))
                ys.append(_f(v["y"]))
        elif isinstance(v, (list, tuple)) and len(v) >= 2:
            xs.append(_f(v[0]))
            ys.append(_f(v[1]))
    if not xs or not ys:
        return None, None
    return _fmt_bounds(min(xs), min(ys), max(xs), max(ys))


def _active_doc_name(br) -> str:
    try:
        info = br.active_document()
        if isinstance(info, dict):
            return str(info.get("name") or info.get("file_name") or info.get("path") or "")
    except Exception:
        pass
    return ""



def _claim_active(br) -> None:
    """写操作前接管当前活动 PCB 文档的编辑锁（避免重启服务后被旧会话占锁拒绝）。"""
    try:
        br.ensure_active_claimed(max_doc_age=0.0, max_claim_age=0.0)
    except Exception:
        pass


def _parse_bounds(left: Any, right: Any, bottom: Any, top: Any) -> tuple[float, float, float, float]:
    try:
        x1 = float(left)
        x2 = float(right)
        y1 = float(bottom)
        y2 = float(top)
    except (TypeError, ValueError) as exc:
        raise ValueError("边界坐标必须是有效数字（单位：mil）") from exc
    if x1 > x2:
        x1, x2 = x2, x1
    if y1 > y2:
        y1, y2 = y2, y1
    if (x2 - x1) < 1.0 or (y2 - y1) < 1.0:
        raise ValueError(f"新板框尺寸过小（宽 {x2 - x1:.2f} mil，高 {y2 - y1:.2f} mil），请检查四条边界线")
    return x1, x2, y1, y2


def _is_outside(
    bl: float,
    bb: float,
    br_x: float,
    bt: float,
    x1: float,
    x2: float,
    y1: float,
    y2: float,
    mode: str,
    tol: float,
) -> bool:
    if mode == "strict":
        return (br_x < x1 - tol) or (bl > x2 + tol) or (bt < y1 - tol) or (bb > y2 + tol)
    if mode == "any_out":
        return (bl < x1 - tol) or (br_x > x2 + tol) or (bb < y1 - tol) or (bt > y2 + tol)
    # center
    cx = (bl + br_x) * 0.5
    cy = (bb + bt) * 0.5
    return (cx < x1 - tol) or (cx > x2 + tol) or (cy < y1 - tol) or (cy > y2 + tol)


def _join_filter(*parts: str) -> str:
    return "|".join(p for p in parts if p)


def read_selected_bounds() -> dict[str, Any]:
    """读取 PCB 中选中的 4 条边界线，提取左/右/下/上四个边界坐标。"""
    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)
    sel = br.selected_objects(
        "ObjectId,Layer,X1,Y1,X2,Y2,Width,Net,Name,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
    )
    if not sel:
        raise ValueError("当前 PCB 中没有选中任何对象，请先选中 4 条边界线（2 条竖直线 + 2 条水平线）")

    verticals: list[dict[str, Any]] = []
    horizontals: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []

    for o in sel:
        oid = str(o.get("ObjectId") or "")
        # ObjectId "4" = eTrackObject
        if oid not in ("4", "eTrackObject", "Track", ""):
            others.append(o)
            continue
        x1 = _f(o.get("X1"), float("nan"))
        y1 = _f(o.get("Y1"), float("nan"))
        x2 = _f(o.get("X2"), float("nan"))
        y2 = _f(o.get("Y2"), float("nan"))
        if any(v != v for v in (x1, y1, x2, y2)):  # NaN check
            others.append(o)
            continue
        dx = abs(x2 - x1)
        dy = abs(y2 - y1)
        layer = str(o.get("Layer") or "")
        if dx <= LINE_ALIGN_TOL_MIL and dy >= MIN_LINE_LEN_MIL:
            verticals.append({
                "coord": (x1 + x2) * 0.5,
                "layer": layer,
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "length_mil": dy,
            })
        elif dy <= LINE_ALIGN_TOL_MIL and dx >= MIN_LINE_LEN_MIL:
            horizontals.append({
                "coord": (y1 + y2) * 0.5,
                "layer": layer,
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "length_mil": dx,
            })
        else:
            others.append(o)

    if len(verticals) != 2 or len(horizontals) != 2:
        raise ValueError(
            f"需要恰好选中 2 条竖直线和 2 条水平线作为四条边界；"
            f"当前选中 {len(sel)} 个对象（竖直线 {len(verticals)} 条、水平线 {len(horizontals)} 条、"
            f"其它/斜线 {len(others)} 个）。"
        )

    verticals.sort(key=lambda item: item["coord"])
    horizontals.sort(key=lambda item: item["coord"])
    left_line, right_line = verticals[0], verticals[1]
    bottom_line, top_line = horizontals[0], horizontals[1]

    left, right, bottom, top = _parse_bounds(
        left_line["coord"], right_line["coord"], bottom_line["coord"], top_line["coord"]
    )
    bounds_mil, bounds_mm = _fmt_bounds(left, bottom, right, top)
    cur_mil, cur_mm = _get_current_outline(br)

    lines_detail = [
        {
            "side": "left",
            "label": "左边界 (X)",
            "layer": left_line["layer"],
            "coord_mil": _r4(left),
            "coord_mm": _mm(left),
            "x1": _r4(left_line["x1"]),
            "y1": _r4(left_line["y1"]),
            "x2": _r4(left_line["x2"]),
            "y2": _r4(left_line["y2"]),
            "length_mm": _mm(left_line["length_mil"]),
        },
        {
            "side": "right",
            "label": "右边界 (X)",
            "layer": right_line["layer"],
            "coord_mil": _r4(right),
            "coord_mm": _mm(right),
            "x1": _r4(right_line["x1"]),
            "y1": _r4(right_line["y1"]),
            "x2": _r4(right_line["x2"]),
            "y2": _r4(right_line["y2"]),
            "length_mm": _mm(right_line["length_mil"]),
        },
        {
            "side": "bottom",
            "label": "下边界 (Y)",
            "layer": bottom_line["layer"],
            "coord_mil": _r4(bottom),
            "coord_mm": _mm(bottom),
            "x1": _r4(bottom_line["x1"]),
            "y1": _r4(bottom_line["y1"]),
            "x2": _r4(bottom_line["x2"]),
            "y2": _r4(bottom_line["y2"]),
            "length_mm": _mm(bottom_line["length_mil"]),
        },
        {
            "side": "top",
            "label": "上边界 (Y)",
            "layer": top_line["layer"],
            "coord_mil": _r4(top),
            "coord_mm": _mm(top),
            "x1": _r4(top_line["x1"]),
            "y1": _r4(top_line["y1"]),
            "x2": _r4(top_line["x2"]),
            "y2": _r4(top_line["y2"]),
            "length_mm": _mm(top_line["length_mil"]),
        },
    ]

    logs = [
        f"读取选中边界成功（文档：{doc or '当前 PCB'}）",
        f"  左 X = {bounds_mm['left']} mm ({bounds_mil['left']} mil) [{left_line['layer']}]",
        f"  右 X = {bounds_mm['right']} mm ({bounds_mil['right']} mil) [{right_line['layer']}]",
        f"  下 Y = {bounds_mm['bottom']} mm ({bounds_mil['bottom']} mil) [{bottom_line['layer']}]",
        f"  上 Y = {bounds_mm['top']} mm ({bounds_mil['top']} mil) [{top_line['layer']}]",
        f"  目标板框尺寸：{bounds_mm['width']} × {bounds_mm['height']} mm"
        f"（{bounds_mil['width']} × {bounds_mil['height']} mil）",
    ]
    if cur_mm:
        logs.append(
            f"  当前板框尺寸：{cur_mm['width']} × {cur_mm['height']} mm"
            f"（X: {cur_mm['left']}..{cur_mm['right']}, Y: {cur_mm['bottom']}..{cur_mm['top']} mm）"
        )

    return {
        "ok": True,
        "doc": doc,
        "bounds_mil": bounds_mil,
        "bounds_mm": bounds_mm,
        "current_outline_mil": cur_mil,
        "current_outline_mm": cur_mm,
        "lines_detail": lines_detail,
        "logs": logs,
    }


def _query_all_objects(br) -> dict[str, list[dict[str, Any]]]:
    """一次批量 obj_query 读取所有待检查对象类型的包围盒与基础信息。"""
    items = []
    for spec in OBJECT_SPECS:
        props = "Layer,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
        if spec["key"] == "component":
            props = "Designator,Pattern,Layer,X,Y,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
        elif spec["key"] == "polygon":
            props = "Name,Net,Layer,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
        elif spec["key"] in ("via", "pad"):
            props = "Net,Layer,X,Y,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
        items.append({
            "object_type": spec["type"],
            "scope": "active_doc",
            "properties": props,
            "filter": spec["base_filter"],
            "limit": 0,
        })
    res = br.tool("obj_query", {"items": items})
    out: dict[str, list[dict[str, Any]]] = {}
    res_items = res.get("items") or []
    for spec, r in zip(OBJECT_SPECS, res_items):
        out[spec["key"]] = list(r.get("objects") or []) if isinstance(r, dict) else []
    return out


def preview_trim(
    left: float,
    right: float,
    bottom: float,
    top: float,
    mode: str = "strict",
    tolerance_mil: float = 0.5,
) -> dict[str, Any]:
    """只读预览：统计新板框外各类元素数量及抽样清单。"""
    t0 = time.time()
    x1, x2, y1, y2 = _parse_bounds(left, right, bottom, top)
    if mode not in VALID_MODES:
        mode = "strict"
    tol = max(0.0, _f(tolerance_mil, 0.5))

    br = bridge_service.get_bridge()
    all_objs = _query_all_objects(br)

    summary: list[dict[str, Any]] = []
    samples: list[dict[str, Any]] = []
    total_all = 0
    total_outside = 0

    for spec in OBJECT_SPECS:
        objs = all_objs.get(spec["key"], [])
        n_total = len(objs)
        n_out = 0
        for o in objs:
            bl = _f(o.get("BoundsLeft"), float("nan"))
            bb = _f(o.get("BoundsBottom"), float("nan"))
            br_x = _f(o.get("BoundsRight"), float("nan"))
            bt = _f(o.get("BoundsTop"), float("nan"))
            if any(v != v for v in (bl, bb, br_x, bt)):
                continue
            if _is_outside(bl, bb, br_x, bt, x1, x2, y1, y2, mode, tol):
                n_out += 1
                if len(samples) < 80:
                    name = (
                        str(o.get("Designator") or "")
                        or str(o.get("Name") or "")
                        or str(o.get("Net") or "")
                        or "—"
                    )
                    samples.append({
                        "type": spec["key"],
                        "label": spec["label"],
                        "name": name,
                        "layer": str(o.get("Layer") or "—"),
                        "center_mm": [_mm((bl + br_x) * 0.5), _mm((bb + bt) * 0.5)],
                    })
        total_all += n_total
        total_outside += n_out
        summary.append({
            "key": spec["key"],
            "label": spec["label"],
            "total": n_total,
            "outside": n_out,
            "keep": n_total - n_out,
        })

    elapsed = round(time.time() - t0, 2)
    mode_label = {
        "strict": "完全在板框外",
        "center": "中心在板框外",
        "any_out": "任意部分超出板框",
    }[mode]
    logs = [
        f"预览扫描完成（耗时 {elapsed} s，判定模式：{mode_label}，容差 {tol} mil）",
        f"  总对象 {total_all} 个，其中板框外待删除 {total_outside} 个：",
    ]
    for row in summary:
        if row["outside"] > 0:
            logs.append(f"    - {row['label']}：{row['outside']} / {row['total']}")

    return {
        "ok": True,
        "mode": mode,
        "tolerance_mil": tol,
        "seconds": elapsed,
        "total_all": total_all,
        "total_outside": total_outside,
        "summary": summary,
        "samples": samples,
        "logs": logs,
    }


def _halfplane_filters(
    x1: float, x2: float, y1: float, y2: float, mode: str, tol: float, obj_key: str
) -> list[str]:
    """构造 4 个半平面 obj_delete 过滤条件。"""
    if mode == "any_out":
        return [
            f"BoundsLeft<{_r4(x1 - tol)}",
            f"BoundsRight>{_r4(x2 + tol)}",
            f"BoundsBottom<{_r4(y1 - tol)}",
            f"BoundsTop>{_r4(y2 + tol)}",
        ]
    if mode == "center" and obj_key in ("component", "via", "pad"):
        return [
            f"X<{_r4(x1 - tol)}",
            f"X>{_r4(x2 + tol)}",
            f"Y<{_r4(y1 - tol)}",
            f"Y>{_r4(y2 + tol)}",
        ]
    # strict (or pass-1 for center on non-point objects)
    return [
        f"BoundsRight<{_r4(x1 - tol)}",
        f"BoundsLeft>{_r4(x2 + tol)}",
        f"BoundsTop<{_r4(y1 - tol)}",
        f"BoundsBottom>{_r4(y2 + tol)}",
    ]


def _run_delete_batch(br, items: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """分批调用 obj_delete(items=...) 并汇总删除数量和错误。"""
    if not items:
        return 0, []
    total_deleted = 0
    errors: list[str] = []
    chunk = 40
    for i in range(0, len(items), chunk):
        sub = items[i:i + chunk]
        res = br.tool("obj_delete", {"items": sub})
        if isinstance(res, dict):
            if "total_deleted" in res:
                total_deleted += int(res.get("total_deleted") or 0)
            else:
                for it in (res.get("items") or res.get("results") or []):
                    if isinstance(it, dict):
                        total_deleted += int(it.get("deleted") or it.get("matched") or 0)
                        if it.get("delete_error"):
                            errors.append(str(it["delete_error"]))
                        elif it.get("error"):
                            errors.append(str(it["error"]))
            if res.get("delete_error"):
                errors.append(str(res["delete_error"]))
    return total_deleted, errors


def apply_trim(
    left: float,
    right: float,
    bottom: float,
    top: float,
    mode: str = "strict",
    tolerance_mil: float = 0.5,
    resize_board: bool = True,
    delete_outside: bool = True,
    delete_ref_lines: bool = False,
    ref_lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行第一步：调整板框 + 删除板框外所有元素。"""
    t0 = time.time()
    x1, x2, y1, y2 = _parse_bounds(left, right, bottom, top)
    if mode not in VALID_MODES:
        mode = "strict"
    tol = max(0.0, _f(tolerance_mil, 0.5))

    br = bridge_service.get_bridge()
    _claim_active(br)
    logs: list[str] = []
    bounds_mil, bounds_mm = _fmt_bounds(x1, y1, x2, y2)

    # 1) 调整板框
    board_resized = False
    if resize_board:
        br.tool("pcb_set_board_shape", {
            "shape": "rectangle",
            "x1": _r4(x1),
            "y1": _r4(y1),
            "x2": _r4(x2),
            "y2": _r4(y2),
        })
        board_resized = True
        logs.append(
            f"✓ 板框已更新为矩形：X=[{bounds_mm['left']}, {bounds_mm['right']}] mm，"
            f"Y=[{bounds_mm['bottom']}, {bounds_mm['top']}] mm"
            f"（{bounds_mm['width']} × {bounds_mm['height']} mm）"
        )

    # 2) 删除板框外元素
    by_type: list[dict[str, Any]] = []
    total_deleted = 0
    all_errors: list[str] = []

    if delete_outside:
        # 2a. 先删器件（避免器件子图元残留）
        # 2b. 再按类型删独立图元与铺铜
        for spec in OBJECT_SPECS:
            key = spec["key"]
            otype = spec["type"]
            base = spec["base_filter"]
            hp = _halfplane_filters(x1, x2, y1, y2, mode, tol, key)
            del_items = [
                {
                    "object_type": otype,
                    "scope": "active_doc",
                    "filter": _join_filter(base, cond),
                }
                for cond in hp
            ]
            deleted, errs = _run_delete_batch(br, del_items)

            # 对于 center 模式下的非点状图元，补删"跨边但中心在框外"的对象
            if mode == "center" and key not in ("component", "via", "pad"):
                q = br.tool("obj_query", {
                    "object_type": otype,
                    "scope": "active_doc",
                    "properties": "Layer,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
                    "filter": base,
                    "limit": 0,
                })
                extra_items = []
                for o in (q.get("objects") or []):
                    bl = _f(o.get("BoundsLeft"), float("nan"))
                    bb = _f(o.get("BoundsBottom"), float("nan"))
                    br_x = _f(o.get("BoundsRight"), float("nan"))
                    bt = _f(o.get("BoundsTop"), float("nan"))
                    if any(v != v for v in (bl, bb, br_x, bt)):
                        continue
                    if _is_outside(bl, bb, br_x, bt, x1, x2, y1, y2, "center", tol):
                        layer = str(o.get("Layer") or "")
                        flt = _join_filter(
                            base,
                            f"Layer={layer}" if layer else "",
                            f"BoundsLeft={o.get('BoundsLeft')}",
                            f"BoundsBottom={o.get('BoundsBottom')}",
                            f"BoundsRight={o.get('BoundsRight')}",
                            f"BoundsTop={o.get('BoundsTop')}",
                        )
                        extra_items.append({
                            "object_type": otype,
                            "scope": "active_doc",
                            "filter": flt,
                        })
                if extra_items:
                    d2, e2 = _run_delete_batch(br, extra_items)
                    deleted += d2
                    errs.extend(e2)

            total_deleted += deleted
            all_errors.extend(errs)
            by_type.append({
                "key": key,
                "label": spec["label"],
                "deleted": deleted,
            })
            if deleted > 0:
                logs.append(f"  - 删除 {spec['label']}：{deleted} 个")

        logs.append(f"✓ 板框外元素清理完成，共删除 {total_deleted} 个对象")

    # 3) 可选：删除 4 条参考边界线
    ref_deleted = 0
    if delete_ref_lines and ref_lines:
        ops = []
        for ln in ref_lines:
            mx = (_f(ln.get("x1")) + _f(ln.get("x2"))) * 0.5
            my = (_f(ln.get("y1")) + _f(ln.get("y2"))) * 0.5
            layer = str(ln.get("layer") or "")
            ops.append({
                "x": _r4(mx),
                "y": _r4(my),
                "layer": layer,
                "object_type": "track",
            })
        if ops:
            r_ref = br.tool("pcb_delete_object", {"items": ops})
            for it in (r_ref.get("items") or []):
                if isinstance(it, dict) and it.get("deleted"):
                    ref_deleted += 1
            logs.append(f"✓ 已删除参考边界线：{ref_deleted} / {len(ops)} 条")

    # 4) 刷新视图并读回当前板框
    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass
    new_mil, new_mm = _get_current_outline(br)

    elapsed = round(time.time() - t0, 2)
    logs.append(f"第一步执行完成（耗时 {elapsed} s）")
    if all_errors:
        logs.append(f"⚠ 部分操作有提示：{'; '.join(all_errors[:5])}")

    return {
        "ok": True,
        "board_resized": board_resized,
        "total_deleted": total_deleted,
        "ref_deleted": ref_deleted,
        "by_type": by_type,
        "bounds_mil": bounds_mil,
        "bounds_mm": bounds_mm,
        "new_outline_mil": new_mil,
        "new_outline_mm": new_mm,
        "errors": all_errors[:10],
        "seconds": elapsed,
        "logs": logs,
    }


# ==================================================================== 第二步：连接片绘制（32 份）

CONNECTOR_NAME_PREFIX = "WC_CONN_"
_STEP2_PLAN: dict[str, Any] | None = None
_STEP2_TTL = 1800.0


def _bbox_of_pts(pts: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _polygon_area_sqmils(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def _detect_qc_blocks(
    br,
    all_polys: list[dict[str, Any]],
    per: float,
) -> tuple[list[dict[str, Any]], float, str]:
    """自动识别 16 个 QC 块（上排 8 个 + 下排 8 个）及上下排 Y 镜像轴。"""
    cq = br.tool("obj_query", {
        "object_type": "eComponentObject",
        "scope": "active_doc",
        "properties": "Designator,Pattern,Layer,X,Y,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "filter": "",
        "limit": 3000,
    })
    comps = (cq or {}).get("objects") or []

    # 收集 TopLayer 上的 Vout_6V 铺铜作为亚 mil 级精确定位锚点
    vout_pours: list[dict[str, Any]] = []
    for c in all_polys:
        if str(c.get("layer") or "") != "TopLayer":
            continue
        if str(c.get("net") or "").lower() != "vout_6v":
            continue
        pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (c.get("pts") or []) if len(p) >= 2]
        if len(pts) < 3:
            continue
        x1, y1, x2, y2 = _bbox_of_pts(pts)
        vout_pours.append({
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "cx": (x1 + x2) * 0.5, "cy": (y1 + y2) * 0.5,
            "name": str(c.get("name") or ""),
        })

    # 按 _U_SR_* 分组器件
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in comps:
        des = str(c.get("Designator") or "")
        if "_U_SR_" in des:
            g = "U_SR_" + des.split("_U_SR_", 1)[1]
            groups.setdefault(g, []).append(c)

    raw_blocks: list[dict[str, Any]] = []
    for g, items in groups.items():
        mos = [
            c for c in items
            if "TTFN" in str(c.get("Pattern") or "").upper()
            or (str(c.get("Designator") or "").startswith("Q") and len(items) >= 4)
        ]
        if len(mos) < 2:
            continue
        cx = sum(_f(c.get("X")) for c in mos) / len(mos)
        cy = sum(_f(c.get("Y")) for c in mos) / len(mos)
        right_mos_x = max(_f(c.get("X")) for c in mos)
        raw_blocks.append({
            "name": g,
            "cx": cx,
            "cy": cy,
            "right_mos_x": right_mos_x,
            "items": items,
            "vout": None,
        })

    anchor_source = "Vout_6V 铺铜锚点"
    if len(raw_blocks) >= 2:
        ys_all = [b["cy"] for b in raw_blocks]
        y_split = (min(ys_all) + max(ys_all)) * 0.5
        for blk in raw_blocks:
            blk["row"] = "top" if blk["cy"] >= y_split else "bottom"
            if vout_pours:
                best_v = min(
                    vout_pours,
                    key=lambda v: abs(v["cx"] - blk["cx"]) + abs(v["cy"] - blk["cy"]),
                )
                if abs(best_v["cx"] - blk["cx"]) < 200.0 and abs(best_v["cy"] - blk["cy"]) < 200.0:
                    blk["vout"] = best_v

        all_have_vout = all(blk["vout"] is not None for blk in raw_blocks)
        if all_have_vout:
            for blk in raw_blocks:
                blk["anchor_x"] = blk["vout"]["x1"]
        else:
            anchor_source = "右侧 MOS 坐标锚点"
            for blk in raw_blocks:
                blk["anchor_x"] = blk["right_mos_x"]
    elif len(vout_pours) >= 2:
        # 兜底：若板上器件已被删光，直接按 TopLayer Vout_6V 铺铜识别 16 块
        anchor_source = "Vout_6V 铺铜锚点（无器件兜底）"
        ys_all = [v["cy"] for v in vout_pours]
        y_split = (min(ys_all) + max(ys_all)) * 0.5
        tops = sorted([v for v in vout_pours if v["cy"] >= y_split], key=lambda v: v["x1"])
        bots = sorted([v for v in vout_pours if v["cy"] < y_split], key=lambda v: v["x1"])
        for i, v in enumerate(tops, 1):
            raw_blocks.append({
                "name": f"QC_T{i:02d}",
                "row": "top",
                "cx": v["cx"],
                "cy": v["cy"],
                "anchor_x": v["x1"],
                "vout": v,
                "items": [],
            })
        for i, v in enumerate(bots, 1):
            raw_blocks.append({
                "name": f"QC_B{i:02d}",
                "row": "bottom",
                "cx": v["cx"],
                "cy": v["cy"],
                "anchor_x": v["x1"],
                "vout": v,
                "items": [],
            })
    else:
        raise ValueError("未能自动识别出 QC 块（既未找到 _U_SR_* 器件分组，也未找到 TopLayer Vout_6V 铺铜）")

    raw_blocks.sort(key=lambda b: (0 if b["row"] == "top" else 1, b["anchor_x"]))

    # 计算精确上下排 Y 镜像轴 y_mid
    top_blks = [b for b in raw_blocks if b["row"] == "top"]
    bot_blks = [b for b in raw_blocks if b["row"] == "bottom"]
    ymid_samples: list[float] = []
    for tb in top_blks:
        if not bot_blks:
            break
        bb = min(bot_blks, key=lambda b: abs(b["anchor_x"] - tb["anchor_x"]))
        if abs(bb["anchor_x"] - tb["anchor_x"]) < 50.0:
            if tb.get("vout") and bb.get("vout"):
                ymid_samples.append((tb["vout"]["y1"] + bb["vout"]["y2"]) * 0.5)
                ymid_samples.append((tb["vout"]["y2"] + bb["vout"]["y1"]) * 0.5)
            else:
                ymid_samples.append((tb["cy"] + bb["cy"]) * 0.5)

    if ymid_samples:
        y_mid = sum(ymid_samples) / len(ymid_samples)
    else:
        cur_mil, _ = _get_current_outline(br)
        if cur_mil:
            y_mid = (cur_mil["bottom"] + cur_mil["top"]) * 0.5
        else:
            ys = [b["cy"] for b in raw_blocks]
            y_mid = (min(ys) + max(ys)) * 0.5

    return raw_blocks, y_mid, anchor_source


def _check_block_coverage(
    blk: dict[str, Any],
    layer: str,
    bbox: tuple[float, float, float, float],
) -> tuple[bool, str]:
    """校验目标连接片是否覆盖该 QC 块指定面右侧的 MOS 与电容阵列。"""
    items = blk.get("items") or []
    if not items:
        return True, "无器件（跳过校验）"

    px1, py1, px2, py2 = bbox
    layer_items = [c for c in items if str(c.get("Layer") or "") == layer]
    mos_list = [
        c for c in layer_items
        if "TTFN" in str(c.get("Pattern") or "").upper()
        or str(c.get("Designator") or "").startswith(("Q8_", "Q9_"))
    ]
    caps = [c for c in layer_items if str(c.get("Pattern") or "").upper() == "C0805"]

    issues: list[str] = []
    if mos_list:
        right_mos = max(mos_list, key=lambda c: _f(c.get("X")))
        qx, qy = _f(right_mos.get("X")), _f(right_mos.get("Y"))
        if not (px1 <= qx <= px2 and py1 <= qy <= py2):
            issues.append(f"未覆盖右MOS({right_mos.get('Designator')})")
    if caps:
        cap_max_x = max(_f(c.get("X")) for c in caps)
        right_caps = [c for c in caps if abs(_f(c.get("X")) - cap_max_x) < 15.0]
        missed = [
            str(c.get("Designator") or "")
            for c in right_caps
            if not (px1 <= _f(c.get("X")) <= px2 and py1 <= _f(c.get("Y")) <= py2)
        ]
        if missed:
            issues.append(f"未覆盖电容({','.join(missed[:2])})")

    if issues:
        return False, "；".join(issues)
    return True, "覆盖右MOS与右电容列"


def step2_read_template() -> dict[str, Any]:
    """第二步：读取选中的连接片模板，并生成覆盖 16 个 QC 块正反面（共 32 份）的完整布置计划。"""
    global _STEP2_PLAN
    t0 = time.time()
    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)

    # 1. 读取选中的铺铜模板
    sel = br.selected_objects(
        "ObjectId,Layer,Net,Name,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
    )
    sel_polys = [
        o for o in (sel or [])
        if str(o.get("ObjectId") or "") in ("10", "ePolyObject", "Polygon")
    ]
    if len(sel_polys) != 1:
        raise ValueError(
            f"请先在 PCB 中仅选中 1 个已绘制的连接片铺铜（Polygon Pour）作为模板；"
            f"当前选中对象 {len(sel or [])} 个，其中铺铜 {len(sel_polys)} 个。"
        )
    sp = sel_polys[0]
    tpl_layer = str(sp.get("Layer") or "")
    if tpl_layer not in ("TopLayer", "BottomLayer"):
        raise ValueError(f"选中的连接片必须在 TopLayer 或 BottomLayer 上，当前在：{tpl_layer}")
    tpl_name = str(sp.get("Name") or "")
    tpl_net = str(sp.get("Net") or "")
    s_bl = _f(sp.get("BoundsLeft"))
    s_bb = _f(sp.get("BoundsBottom"))
    s_br = _f(sp.get("BoundsRight"))
    s_bt = _f(sp.get("BoundsTop"))

    # 2. 读取全板所有铺铜轮廓（拿到模板精确顶点 + 现有铺铜用于定位与判重）
    all_polys, per = br.read_copper_all("polygon", page_size=25000)

    # 精确匹配模板铺铜
    tpl_cu = None
    best_dist = 1e18
    for c in all_polys:
        if str(c.get("layer") or "") != tpl_layer:
            continue
        pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (c.get("pts") or []) if len(p) >= 2]
        if len(pts) < 3:
            continue
        bx1, by1, bx2, by2 = _bbox_of_pts(pts)
        d = abs(bx1 - s_bl) + abs(by1 - s_bb) + abs(bx2 - s_br) + abs(by2 - s_bt)
        if tpl_name and str(c.get("name") or "") == tpl_name:
            d -= 0.5  # 同名优先
        if d < best_dist:
            best_dist = d
            tpl_cu = (c, pts, (bx1, by1, bx2, by2))

    if tpl_cu is None or best_dist > 20.0:
        raise ValueError("未能从当前 PCB 铺铜列表中匹配到选中的连接片轮廓，请重试")

    _, tpl_pts, tpl_bbox = tpl_cu

    # 读取模板铺铜属性（PourOver / RemoveDead）
    # Altium TPolygonPourOver: 0=None, 1=AllSameNet, 2=SameNetPolygonsOnly
    pour_over = True
    pour_over_ord = "2"
    remove_dead = False
    if tpl_name:
        pq = br.tool("obj_query", {
            "object_type": "polygon",
            "scope": "active_doc",
            "properties": "Name,Net,PourOver,RemoveDead",
            "filter": f"Name={tpl_name}",
            "limit": 5,
        })
        objs = (pq or {}).get("objects") or []
        if objs:
            o0 = objs[0]
            tpl_net = str(o0.get("Net") or tpl_net)
            rd = str(o0.get("RemoveDead") or "").lower()
            if rd in ("true", "1"):
                remove_dead = True
            elif rd in ("false", "0"):
                remove_dead = False
            po = str(o0.get("PourOver") or "").strip()
            if po in ("0", "1", "2"):
                pour_over_ord = po
                pour_over = (po != "0")

    # 3. 识别 16 个 QC 块与上下排 Y 镜像轴
    blocks, y_mid, anchor_source = _detect_qc_blocks(br, all_polys, per)

    # 找到模板所属的 QC 块
    tpl_cx = (tpl_bbox[0] + tpl_bbox[2]) * 0.5
    tpl_cy = (tpl_bbox[1] + tpl_bbox[3]) * 0.5
    ref_blk = min(blocks, key=lambda b: abs(b["cx"] - tpl_cx) + abs(b["cy"] - tpl_cy))

    # 索引 TopLayer/BottomLayer 已有铺铜的 bbox 与名称，用于防重复生成
    existing_by_layer: dict[str, list[tuple[str, tuple[float, float, float, float]]]] = {
        "TopLayer": [],
        "BottomLayer": [],
    }
    for c in all_polys:
        ly = str(c.get("layer") or "")
        if ly not in existing_by_layer:
            continue
        pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (c.get("pts") or []) if len(p) >= 2]
        if len(pts) < 3:
            continue
        existing_by_layer[ly].append((str(c.get("name") or ""), _bbox_of_pts(pts)))

    # 4. 生成 16 × 2 = 32 份目标连接片计划
    targets: list[dict[str, Any]] = []
    n_template = 0
    n_exists = 0
    n_pending = 0
    n_cov_ok = 0

    for idx, blk in enumerate(blocks, 1):
        dx = blk["anchor_x"] - ref_blk["anchor_x"]
        same_row = blk["row"] == ref_blk["row"]
        if same_row:
            pts_t = [(_r4(x + dx), _r4(y)) for x, y in tpl_pts]
        else:
            pts_t = [(_r4(x + dx), _r4(2.0 * y_mid - y)) for x, y in reversed(tpl_pts)]
        bbox_t = _bbox_of_pts(pts_t)

        for layer in ("TopLayer", "BottomLayer"):
            side_tag = "TOP" if layer == "TopLayer" else "BOT"
            name_t = f"{CONNECTOR_NAME_PREFIX}{idx:02d}_{blk['name']}_{side_tag}"
            is_tpl = (blk["name"] == ref_blk["name"] and layer == tpl_layer)

            if is_tpl:
                status = "template"
                status_label = "模板 (已有)"
                n_template += 1
            else:
                dup = False
                for ex_name, ex_bb in existing_by_layer[layer]:
                    if ex_name == name_t or (
                        abs(ex_bb[0] - bbox_t[0]) <= 2.0
                        and abs(ex_bb[1] - bbox_t[1]) <= 2.0
                        and abs(ex_bb[2] - bbox_t[2]) <= 2.0
                        and abs(ex_bb[3] - bbox_t[3]) <= 2.0
                    ):
                        dup = True
                        break
                if dup:
                    status = "exists"
                    status_label = "已存在 (跳过)"
                    n_exists += 1
                else:
                    status = "pending"
                    status_label = "待生成"
                    n_pending += 1

            if is_tpl:
                transform = "模板原位"
            elif same_row and abs(dx) < 0.01:
                transform = "换面同坐标"
            elif same_row:
                transform = f"X 平移 {dx * MIL_TO_MM:+.3f} mm"
            else:
                transform = f"Y 镜像 + X 平移 {dx * MIL_TO_MM:+.3f} mm"

            cov_ok, cov_note = _check_block_coverage(blk, layer, bbox_t)
            if cov_ok:
                n_cov_ok += 1

            targets.append({
                "seq": len(targets) + 1,
                "block_index": idx,
                "block": blk["name"],
                "row": blk["row"],
                "row_label": "上排" if blk["row"] == "top" else "下排",
                "layer": layer,
                "layer_label": "Top面" if layer == "TopLayer" else "Bottom面",
                "name": tpl_name if is_tpl else name_t,
                "transform": transform,
                "status": status,
                "status_label": status_label,
                "coverage_ok": cov_ok,
                "coverage_note": cov_note,
                "bbox_mm": [_mm(bbox_t[0]), _mm(bbox_t[1]), _mm(bbox_t[2]), _mm(bbox_t[3])],
                "pts": pts_t,
            })

    tpl_area_mm2 = round(_polygon_area_sqmils(tpl_pts) * (MIL_TO_MM ** 2), 3)
    tpl_w_mm = _mm(tpl_bbox[2] - tpl_bbox[0])
    tpl_h_mm = _mm(tpl_bbox[3] - tpl_bbox[1])

    token = uuid.uuid4().hex
    _STEP2_PLAN = {
        "token": token,
        "ts": time.time(),
        "doc": doc,
        "template": {
            "name": tpl_name,
            "layer": tpl_layer,
            "net": tpl_net,
            "vertices": len(tpl_pts),
            "pour_over": pour_over,
            "pour_over_ord": pour_over_ord,
            "remove_dead": remove_dead,
            "area_mm2": tpl_area_mm2,
            "size_mm": [tpl_w_mm, tpl_h_mm],
            "bbox_mm": [_mm(tpl_bbox[0]), _mm(tpl_bbox[1]), _mm(tpl_bbox[2]), _mm(tpl_bbox[3])],
            "source_block": ref_blk["name"],
            "source_row": ref_blk["row"],
        },
        "y_mid_mil": _r4(y_mid),
        "y_mid_mm": _mm(y_mid),
        "anchor_source": anchor_source,
        "targets": targets,
    }

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"读取连接片模板成功（耗时 {elapsed} s，文档：{doc or '当前 PCB'}）",
        f"  模板：{tpl_name or '(无名)'} | 层：{tpl_layer} | 网络：{tpl_net or 'No Net'} | 顶点数：{len(tpl_pts)} | 面积：{tpl_area_mm2} mm²",
        f"  模板尺寸：{tpl_w_mm} × {tpl_h_mm} mm | 归属 QC 块：{ref_blk['name']}（{'上排' if ref_blk['row'] == 'top' else '下排'}）",
        f"  自动识别 QC 块：{len(blocks)} 块（上下排镜像轴 Y = {_mm(y_mid)} mm / {_r4(y_mid)} mil，定位依据：{anchor_source}）",
        f"  连接片规划：总计 {len(targets)} 份（模板 {n_template} 份、已存在 {n_exists} 份、待生成 {n_pending} 份），右侧覆盖校验通过 {n_cov_ok}/{len(targets)}",
    ]

    return {
        "ok": True,
        "token": token,
        "doc": doc,
        "seconds": elapsed,
        "template": _STEP2_PLAN["template"],
        "y_mid_mil": _r4(y_mid),
        "y_mid_mm": _mm(y_mid),
        "anchor_source": anchor_source,
        "block_count": len(blocks),
        "summary": {
            "total": len(targets),
            "template": n_template,
            "exists": n_exists,
            "pending": n_pending,
            "coverage_ok": n_cov_ok,
        },
        "targets": [
            {k: v for k, v in t.items() if k != "pts"}
            for t in targets
        ],
        "logs": logs,
    }


def step2_apply(token: str, repour: bool = True) -> dict[str, Any]:
    """执行第二步：批量放置剩余连接片（补齐 16 个 QC 块正反面共 32 份）。"""
    global _STEP2_PLAN
    if not _STEP2_PLAN or _STEP2_PLAN.get("token") != token:
        raise ValueError("连接片计划不存在或已过期，请先重新点击「读取选中连接片模板」")
    if time.time() - float(_STEP2_PLAN.get("ts") or 0) > _STEP2_TTL:
        _STEP2_PLAN = None
        raise ValueError("连接片计划已超时，请重新读取模板")

    t0 = time.time()
    br = bridge_service.get_bridge()
    _claim_active(br)
    tpl = _STEP2_PLAN["template"]
    targets = _STEP2_PLAN["targets"]

    pending = [t for t in targets if t["status"] == "pending"]
    if not pending:
        return {
            "ok": True,
            "created": 0,
            "skipped": len(targets),
            "failed": 0,
            "repoured": 0,
            "seconds": 0.0,
            "logs": ["所有 32 份连接片均已存在，无需重复生成。"],
        }

    poly_tasks = []
    for t in pending:
        poly_tasks.append({
            "points": [[p[0], p[1]] for p in t["pts"]],
            "net": tpl["net"],
            "layer": t["layer"],
            "name": t["name"],
            "pour_over": bool(tpl["pour_over"]),
            "remove_dead": bool(tpl["remove_dead"]),
            "pour": False,
        })

    replies = br.tool_items("pcb_place_polygon", poly_tasks, chunk_size=40)
    created = 0
    failed = 0
    new_names: list[str] = []
    logs: list[str] = []

    for t, r in zip(pending, replies):
        if isinstance(r, dict) and (r.get("placed") or r.get("success")):
            created += 1
            new_names.append(t["name"])
        else:
            failed += 1
            err = r.get("error") if isinstance(r, dict) else str(r)
            logs.append(f"❌ {t['name']} ({t['layer']}) 生成失败：{err}")

    logs.insert(0, f"✓ 批量放置连接片完成：成功 {created} 份，失败 {failed} 份（原有 {len(targets) - len(pending)} 份，总计 {created + len(targets) - len(pending)} 份）")

    po_ord = str(tpl.get("pour_over_ord") or "2")
    if new_names and po_ord in ("0", "1", "2"):
        try:
            br.tool("obj_modify", {
                "object_type": "polygon",
                "scope": "active_doc",
                "filter": f"Name~{CONNECTOR_NAME_PREFIX}*",
                "set": f"PourOver={po_ord}",
            })
        except Exception:
            pass

    repoured = 0
    if repour and new_names:
        try:
            br.tool("pcb_repour_polygons", {"names": new_names, "timeout": 180})
            repoured = len(new_names)
            logs.append(f"✓ 已触发 {repoured} 份新建连接片 Repour")
        except Exception as exc:
            logs.append(f"⚠ Repour 提示：{exc}")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    _STEP2_PLAN = None
    elapsed = round(time.time() - t0, 2)
    logs.append(f"第二步执行完成（耗时 {elapsed} s）")

    return {
        "ok": True,
        "created": created,
        "skipped": len(targets) - len(pending),
        "failed": failed,
        "repoured": repoured,
        "seconds": elapsed,
        "logs": logs,
    }


def step2_clear() -> dict[str, Any]:
    """删除由第二步批量生成的连接片（名称以 WC_CONN_ 开头），保留手绘模板。"""
    t0 = time.time()
    br = bridge_service.get_bridge()
    _claim_active(br)
    res = br.tool("obj_delete", {
        "object_type": "polygon",
        "scope": "active_doc",
        "filter": f"Name~{CONNECTOR_NAME_PREFIX}*",
    })
    deleted = int((res or {}).get("matched") or (res or {}).get("deleted") or 0)
    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass
    elapsed = round(time.time() - t0, 2)
    return {
        "ok": True,
        "deleted": deleted,
        "seconds": elapsed,
        "logs": [f"✓ 已清除第二步生成的连接片 {deleted} 份（已保留原手绘模板，耗时 {elapsed} s）"],
    }


# ==================================================================== 第三步：删除所有器件 + 连接片赋网络

def _find_connector_polygons(br) -> list[dict[str, Any]]:
    """查找全部 32 份连接片铺铜（31 份 WC_CONN_* + 1 份原始手绘模板）。"""
    all_polys, per = br.read_copper_all("polygon", page_size=25000)
    pg = br.tool("pcb_get_polygons", {}) or {}
    meta_list = pg.get("polygons") or []

    # 统计名称出现次数，用于判断是否唯一
    name_counts: dict[str, int] = {}
    meta_by_name: dict[str, dict[str, Any]] = {}
    for m in meta_list:
        nm = str(m.get("name") or "")
        if nm:
            name_counts[nm] = name_counts.get(nm, 0) + 1
            meta_by_name.setdefault(nm, m)

    tb_polys: list[dict[str, Any]] = []
    for c in all_polys:
        ly = str(c.get("layer") or "")
        if ly not in ("TopLayer", "BottomLayer"):
            continue
        pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (c.get("pts") or []) if len(p) >= 2]
        if len(pts) < 3:
            continue
        bx1, by1, bx2, by2 = _bbox_of_pts(pts)
        nm = str(c.get("name") or "")
        meta = meta_by_name.get(nm) if name_counts.get(nm) == 1 else None
        tb_polys.append({
            "name": nm,
            "layer": ly,
            "layer_label": "Top面" if ly == "TopLayer" else "Bottom面",
            "net": str(c.get("net") or ""),
            "vertices": len(pts),
            "bbox": (bx1, by1, bx2, by2),
            "bbox_mm": [_mm(bx1), _mm(by1), _mm(bx2), _mm(by2)],
            "w": bx2 - bx1,
            "h": by2 - by1,
            "area_mm2": round(_polygon_area_sqmils(pts) * (MIL_TO_MM ** 2), 3),
            "index": meta.get("index") if meta else None,
            "name_unique": name_counts.get(nm, 0) == 1,
            "copper_pieces": int((meta or {}).get("copper_pieces") or 0),
            "is_generated": nm.upper().startswith(CONNECTOR_NAME_PREFIX),
        })

    generated = [p for p in tb_polys if p["is_generated"]]
    matched: list[dict[str, Any]] = list(generated)
    matched_keys = {(p["name"], p["layer"], round(p["bbox"][0], 1), round(p["bbox"][1], 1)) for p in matched}

    # 匹配原始手绘模板：与任意 WC_CONN_* 在对立面具有相同包围盒（±2 mil）
    if generated:
        ref_w = generated[0]["w"]
        ref_h = generated[0]["h"]
        ref_v = generated[0]["vertices"]

        for p in tb_polys:
            key = (p["name"], p["layer"], round(p["bbox"][0], 1), round(p["bbox"][1], 1))
            if key in matched_keys:
                continue
            bx1, by1, bx2, by2 = p["bbox"]
            opp_layer = "BottomLayer" if p["layer"] == "TopLayer" else "TopLayer"
            same_opp = any(
                g["layer"] == opp_layer
                and abs(g["bbox"][0] - bx1) <= 2.0
                and abs(g["bbox"][1] - by1) <= 2.0
                and abs(g["bbox"][2] - bx2) <= 2.0
                and abs(g["bbox"][3] - by2) <= 2.0
                for g in generated
            )
            same_shape = (
                abs(p["w"] - ref_w) <= 2.0
                and abs(p["h"] - ref_h) <= 2.0
                and p["vertices"] == ref_v
                and p["net"] == ""
            )
            if same_opp or same_shape:
                p["source_tag"] = "手绘模板"
                matched.append(p)
                matched_keys.add(key)

    for p in matched:
        if "source_tag" not in p:
            p["source_tag"] = "批量生成"

    # 按排（上排优先）→ X 坐标 → 层（Top 优先）排序
    if matched:
        ys = [(p["bbox"][1] + p["bbox"][3]) * 0.5 for p in matched]
        y_split = (min(ys) + max(ys)) * 0.5
        matched.sort(
            key=lambda p: (
                0 if ((p["bbox"][1] + p["bbox"][3]) * 0.5) >= y_split else 1,
                round(p["bbox"][0], 1),
                0 if p["layer"] == "TopLayer" else 1,
            )
        )
    return matched


def step3_scan(target_net: str = "Vout_6V") -> dict[str, Any]:
    """第三步只读扫描：统计待删除器件数量 + 识别全部连接片及其当前网络。"""
    t0 = time.time()
    target_net = str(target_net or "Vout_6V").strip() or "Vout_6V"
    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)

    # 1. 统计全板器件
    cq = br.tool("obj_query", {
        "object_type": "eComponentObject",
        "scope": "active_doc",
        "properties": "Designator,Pattern,Layer",
        "filter": "",
        "limit": 5000,
    })
    comps = (cq or {}).get("objects") or []
    by_pattern: dict[str, int] = {}
    by_layer: dict[str, int] = {}
    for c in comps:
        pat = str(c.get("Pattern") or "(未知封装)")
        ly = str(c.get("Layer") or "(未知层)")
        by_pattern[pat] = by_pattern.get(pat, 0) + 1
        by_layer[ly] = by_layer.get(ly, 0) + 1
    pattern_summary = [
        {"pattern": k, "count": v}
        for k, v in sorted(by_pattern.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    # 2. 校验目标网络是否存在
    nets_res = br.tool("pcb_get_nets", {}) or {}
    all_nets = list(nets_res.get("nets") or [])
    net_exists = target_net in all_nets

    # 3. 识别全部连接片
    connectors = _find_connector_polygons(br)
    need_update = sum(1 for p in connectors if p["net"] != target_net)
    already_ok = len(connectors) - need_update

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"第三步扫描完成（耗时 {elapsed} s，文档：{doc or '当前 PCB'}）",
        f"  当前板上器件总数：{len(comps)} 个（" + "，".join(f"{k}: {v}" for k, v in sorted(by_layer.items())) + "）"
        if comps else "  当前板上器件总数：0 个（已清空）",
        f"  识别连接片：{len(connectors)} 份（待赋网络 {need_update} 份，已为 {target_net} {already_ok} 份）",
        f"  目标网络 {target_net}：{'存在' if net_exists else '⚠ 未在当前 PCB 网络表中找到'}",
    ]

    return {
        "ok": True,
        "doc": doc,
        "seconds": elapsed,
        "target_net": target_net,
        "net_exists": net_exists,
        "component_count": len(comps),
        "component_by_layer": by_layer,
        "component_by_pattern": pattern_summary,
        "connector_summary": {
            "total": len(connectors),
            "need_update": need_update,
            "already_ok": already_ok,
        },
        "connectors": [
            {
                "seq": i + 1,
                "name": p["name"],
                "layer": p["layer"],
                "layer_label": p["layer_label"],
                "net": p["net"],
                "source_tag": p["source_tag"],
                "area_mm2": p["area_mm2"],
                "bbox_mm": p["bbox_mm"],
                "copper_pieces": p["copper_pieces"],
                "need_update": p["net"] != target_net,
            }
            for i, p in enumerate(connectors)
        ],
        "logs": logs,
    }


def step3_apply(
    target_net: str = "Vout_6V",
    delete_components: bool = True,
    assign_net: bool = True,
    repour: bool = True,
) -> dict[str, Any]:
    """执行第三步：必须先删除板上所有 Component，再将 32 个连接片网络赋为 Vout_6V，最后可选重铺。"""
    t0 = time.time()
    target_net = str(target_net or "Vout_6V").strip() or "Vout_6V"
    br = bridge_service.get_bridge()
    _claim_active(br)
    logs: list[str] = []

    # 1. 第一顺序：先删除板上所有 Component
    components_deleted = 0
    components_remaining = 0
    if delete_components:
        del_res = br.tool("obj_delete", {
            "object_type": "eComponentObject",
            "scope": "active_doc",
            "filter": "",
            "confirm_delete_all": True,
        }) or {}
        del_err = del_res.get("error") or del_res.get("delete_error") or del_res.get("_raw")
        components_deleted = int(del_res.get("matched") or del_res.get("deleted") or 0)
        rem_res = br.tool("obj_count", {
            "object_type": "eComponentObject",
            "scope": "active_doc",
            "filter": "",
        }) or {}
        components_remaining = int(rem_res.get("count") or 0)
        if del_err and components_deleted == 0:
            logs.append(f"❌ 删除全板器件失败：{del_err}")
            raise RuntimeError(f"删除全板器件失败，已中止后续赋网络操作：{del_err}")
        logs.append(
            f"✓ [1/3] 已删除全板器件：{components_deleted} 个"
            + (f"（残留 {components_remaining} 个）" if components_remaining else "（板上器件已清空）")
        )

    # 2. 第二顺序：再给全部 32 份连接片赋目标网络
    connectors = _find_connector_polygons(br)
    connectors_found = len(connectors)
    connectors_updated = 0
    connectors_skipped = 0
    connectors_failed = 0
    connector_names: list[str] = []

    if assign_net:
        nets_res = br.tool("pcb_get_nets", {}) or {}
        all_nets = list(nets_res.get("nets") or [])
        if target_net not in all_nets:
            raise ValueError(f"当前 PCB 中不存在网络 '{target_net}'，无法赋值")

        mod_items: list[dict[str, Any]] = []
        mod_meta: list[dict[str, Any]] = []
        for p in connectors:
            if p["name"]:
                connector_names.append(p["name"])
            if p["net"] == target_net:
                connectors_skipped += 1
                continue
            item: dict[str, Any] = {"name": p["name"], "net": target_net}
            if not p["name_unique"] and p["index"] is not None:
                item["index"] = p["index"]
            mod_items.append(item)
            mod_meta.append(p)

        mod_err_logs: list[str] = []
        if mod_items:
            replies = br.tool_items("pcb_modify_polygon", mod_items, chunk_size=40)
            for p, r in zip(mod_meta, replies):
                if isinstance(r, dict) and (r.get("success") or r.get("modified")):
                    connectors_updated += 1
                else:
                    connectors_failed += 1
                    err = r.get("error") or r.get("not_applied") if isinstance(r, dict) else str(r)
                    mod_err_logs.append(f"❌ 连接片 {p['name']} 赋网络失败：{err}")

        logs.append(
            f"{'⚠' if connectors_failed else '✓'} [2/3] 连接片赋网络完成（目标网络：{target_net}）："
            f"更新 {connectors_updated} 份，原已一致 {connectors_skipped} 份"
            + (f"，失败 {connectors_failed} 份" if connectors_failed else "")
            + f"（共识别 {connectors_found} 份）"
        )
        logs.extend(mod_err_logs)

    # 3. 第三顺序：可选对全部连接片执行 Repour
    repoured = 0
    poured_with_copper = 0
    if repour and connector_names:
        try:
            br.tool("pcb_repour_polygons", {"names": connector_names, "timeout": 180})
            repoured = len(connector_names)
            chk = br.tool("pcb_get_polygons", {}) or {}
            by_nm = {str(x.get("name") or ""): x for x in (chk.get("polygons") or [])}
            for nm in connector_names:
                if int((by_nm.get(nm) or {}).get("copper_pieces") or 0) > 0:
                    poured_with_copper += 1
            logs.append(
                f"✓ [3/3] 已对 {repoured} 份连接片执行 Repour（有效铺铜 {poured_with_copper}/{repoured} 份）"
            )
        except Exception as exc:
            logs.append(f"⚠ Repour 提示：{exc}")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    elapsed = round(time.time() - t0, 2)
    logs.append(f"第三步执行完成（耗时 {elapsed} s）")

    return {
        "ok": True,
        "target_net": target_net,
        "components_deleted": components_deleted,
        "components_remaining": components_remaining,
        "connectors_found": connectors_found,
        "connectors_updated": connectors_updated,
        "connectors_skipped": connectors_skipped,
        "connectors_failed": connectors_failed,
        "repoured": repoured,
        "poured_with_copper": poured_with_copper,
        "seconds": elapsed,
        "logs": logs,
    }


# ==================================================================== 第四步：NetJP 改网 + 清理 SGND

DEFAULT_JP_PATTERN = "NetJP*_U_SR_Cout*_*"


def _resolve_net_case(br, wanted: str) -> tuple[str, bool, list[str]]:
    """不区分大小写匹配板上真实网络名，返回 (解析后的网络名, 是否存在, 全板网络列表)。"""
    nets_res = br.tool("pcb_get_nets", {}) or {}
    all_nets = list(nets_res.get("nets") or [])
    w = str(wanted or "").strip()
    if not w:
        return "", False, all_nets
    if w in all_nets:
        return w, True, all_nets
    low = w.lower()
    for n in all_nets:
        if str(n).lower() == low:
            return str(n), True, all_nets
    return w, False, all_nets


def _match_wildcard_ci(text: str, pattern: str) -> bool:
    import fnmatch
    return fnmatch.fnmatch(str(text or "").lower(), str(pattern or "").lower())


def step4_scan(
    jp_pattern: str = DEFAULT_JP_PATTERN,
    target_net: str = "Vout_6V",
    delete_net: str = "SGND",
) -> dict[str, Any]:
    """第四步只读扫描：统计 NetJP*_U_SR_Cout*_* 过孔/铺铜，以及 SGND 安装孔/过孔/铺铜。"""
    t0 = time.time()
    jp_pattern = str(jp_pattern or DEFAULT_JP_PATTERN).strip() or DEFAULT_JP_PATTERN
    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)

    resolved_target, target_exists, all_nets = _resolve_net_case(br, target_net or "Vout_6V")
    resolved_delete, delete_exists, _ = _resolve_net_case(br, delete_net or "SGND")

    # 匹配到的 NetJP* 网络清单
    jp_nets = sorted([n for n in all_nets if _match_wildcard_ci(n, jp_pattern)])

    # 一次批量查询：JP 过孔 + SGND 过孔 + SGND 安装孔(Pad)
    q_items = [
        {
            "object_type": "eViaObject",
            "scope": "active_doc",
            "properties": "Net,Layer,X,Y,Size,HoleSize",
            "filter": f"Net~{jp_pattern}",
            "limit": 0,
        },
        {
            "object_type": "eViaObject",
            "scope": "active_doc",
            "properties": "Net,Layer,X,Y,Size,HoleSize",
            "filter": f"Net={resolved_delete}",
            "limit": 0,
        },
        {
            "object_type": "ePadObject",
            "scope": "active_doc",
            "properties": "Name,Net,Layer,X,Y,HoleSize",
            "filter": f"Net={resolved_delete}",
            "limit": 0,
        },
    ]
    q_res = br.tool("obj_query", {"items": q_items}) or {}
    r_items = q_res.get("items") or []
    jp_vias = list((r_items[0] or {}).get("objects") or []) if len(r_items) > 0 else []
    del_vias = list((r_items[1] or {}).get("objects") or []) if len(r_items) > 1 else []
    del_pads = list((r_items[2] or {}).get("objects") or []) if len(r_items) > 2 else []

    # 查询铺铜（用 pcb_get_polygons，同时拿到层与面积信息）
    pg = br.tool("pcb_get_polygons", {}) or {}
    all_polys = list(pg.get("polygons") or [])
    jp_polys = [p for p in all_polys if _match_wildcard_ci(str(p.get("net") or ""), jp_pattern)]
    del_polys = [p for p in all_polys if str(p.get("net") or "").lower() == resolved_delete.lower()]

    # 按网络汇总 JP 过孔与铺铜
    jp_via_by_net: dict[str, int] = {}
    for v in jp_vias:
        nm = str(v.get("Net") or "")
        jp_via_by_net[nm] = jp_via_by_net.get(nm, 0) + 1
    jp_poly_by_net: dict[str, int] = {}
    for p in jp_polys:
        nm = str(p.get("net") or "")
        jp_poly_by_net[nm] = jp_poly_by_net.get(nm, 0) + 1

    jp_breakdown = []
    for n in sorted(set(jp_nets) | set(jp_via_by_net) | set(jp_poly_by_net)):
        vc = jp_via_by_net.get(n, 0)
        pc = jp_poly_by_net.get(n, 0)
        if vc or pc:
            jp_breakdown.append({"net": n, "vias": vc, "polygons": pc})

    del_poly_by_layer: dict[str, int] = {}
    for p in del_polys:
        ly = str(p.get("layer") or "—")
        del_poly_by_layer[ly] = del_poly_by_layer.get(ly, 0) + 1

    del_pad_details = [
        {
            "name": str(o.get("Name") or "—"),
            "layer": str(o.get("Layer") or "—"),
            "x_mm": _mm(_f(o.get("X"))),
            "y_mm": _mm(_f(o.get("Y"))),
            "hole_mm": _mm(_f(o.get("HoleSize"))),
        }
        for o in del_pads
    ]

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"第四步扫描完成（耗时 {elapsed} s，文档：{doc or '当前 PCB'}）",
        f"  [重赋网络 → {resolved_target}] 匹配规则 {jp_pattern}（{len(jp_breakdown)} 个有效网络）："
        f"过孔 {len(jp_vias)} 个，铺铜 {len(jp_polys)} 个",
        f"  [删除 {resolved_delete}] 安装孔(Pad) {len(del_pads)} 个，过孔(Via) {len(del_vias)} 个，铺铜(Polygon) {len(del_polys)} 个"
        + (f"（" + "，".join(f"{k}: {v}" for k, v in sorted(del_poly_by_layer.items())) + "）" if del_poly_by_layer else ""),
    ]
    if not target_exists:
        logs.append(f"  ⚠ 目标网络 {resolved_target} 未在当前 PCB 网络表中找到")

    return {
        "ok": True,
        "doc": doc,
        "seconds": elapsed,
        "jp_pattern": jp_pattern,
        "target_net": resolved_target,
        "target_exists": target_exists,
        "delete_net": resolved_delete,
        "delete_exists": delete_exists,
        "reassign": {
            "net_count": len(jp_breakdown),
            "vias": len(jp_vias),
            "polygons": len(jp_polys),
            "breakdown": jp_breakdown,
        },
        "delete": {
            "pads": len(del_pads),
            "vias": len(del_vias),
            "polygons": len(del_polys),
            "total": len(del_pads) + len(del_vias) + len(del_polys),
            "pad_details": del_pad_details,
            "poly_by_layer": del_poly_by_layer,
        },
        "logs": logs,
    }


def step4_apply(
    jp_pattern: str = DEFAULT_JP_PATTERN,
    target_net: str = "Vout_6V",
    delete_net: str = "SGND",
    reassign_jp: bool = True,
    delete_sgnd: bool = True,
    repour_target: bool = True,
) -> dict[str, Any]:
    """执行第四步：
    1) 将所有 NetJPx_U_SR_Coutx_x 的过孔与铺铜网络重赋为 Vout_6V；
    2) 删除所有网络为 SGND 的安装孔(Pad) / 过孔(Via) / 铺铜(Polygon)；
    3) 可选：对 TopLayer / BottomLayer 的 Vout_6V 铺铜执行 clean_first Repour。
    """
    t0 = time.time()
    jp_pattern = str(jp_pattern or DEFAULT_JP_PATTERN).strip() or DEFAULT_JP_PATTERN
    br = bridge_service.get_bridge()
    _claim_active(br)
    logs: list[str] = []

    resolved_target, target_exists, _ = _resolve_net_case(br, target_net or "Vout_6V")
    resolved_delete, _, _ = _resolve_net_case(br, delete_net or "SGND")

    if reassign_jp and not target_exists:
        raise ValueError(f"当前 PCB 中不存在目标网络 '{resolved_target}'，无法重赋网络")

    # 1. 将 NetJP*_U_SR_Cout*_* 的过孔与铺铜网络重赋为 target_net
    jp_vias_updated = 0
    jp_polys_updated = 0
    if reassign_jp:
        rv = br.tool("obj_modify", {
            "object_type": "eViaObject",
            "scope": "active_doc",
            "filter": f"Net~{jp_pattern}",
            "set": f"Net={resolved_target}",
        }) or {}
        if rv.get("error"):
            raise RuntimeError(f"重赋 NetJP 过孔网络失败：{rv.get('error')}")
        jp_vias_updated = int(rv.get("matched") or 0)

        rp = br.tool("obj_modify", {
            "object_type": "polygon",
            "scope": "active_doc",
            "filter": f"Net~{jp_pattern}",
            "set": f"Net={resolved_target}",
        }) or {}
        if rp.get("error"):
            raise RuntimeError(f"重赋 NetJP 铺铜网络失败：{rp.get('error')}")
        jp_polys_updated = int(rp.get("matched") or 0)

        logs.append(
            f"✓ [1/3] NetJP 重赋网络 → {resolved_target}："
            f"过孔 {jp_vias_updated} 个，铺铜 {jp_polys_updated} 个"
        )

    # 2. 删除所有网络为 SGND 的安装孔(Pad) / 过孔(Via) / 铺铜(Polygon)
    del_pads = 0
    del_vias = 0
    del_polys = 0
    if delete_sgnd:
        del_items = [
            {"object_type": "ePadObject", "scope": "active_doc", "filter": f"Net={resolved_delete}"},
            {"object_type": "eViaObject", "scope": "active_doc", "filter": f"Net={resolved_delete}"},
            {"object_type": "polygon",    "scope": "active_doc", "filter": f"Net={resolved_delete}"},
        ]
        d_res = br.tool("obj_delete", {"items": del_items}) or {}
        r_list = d_res.get("items") or d_res.get("results") or []
        counts = []
        errs = []
        for it in r_list:
            if isinstance(it, dict):
                counts.append(int(it.get("deleted") or it.get("matched") or 0))
                if it.get("error") or it.get("delete_error"):
                    errs.append(str(it.get("error") or it.get("delete_error")))
            else:
                counts.append(0)
        if len(counts) >= 3:
            del_pads, del_vias, del_polys = counts[0], counts[1], counts[2]
        if errs:
            logs.append(f"⚠ 删除 {resolved_delete} 部分提示：{'; '.join(errs)}")
        logs.append(
            f"✓ [2/3] 已删除 {resolved_delete} 对象："
            f"安装孔(Pad) {del_pads} 个，过孔(Via) {del_vias} 个，铺铜(Polygon) {del_polys} 个"
            f"（合计 {del_pads + del_vias + del_polys} 个）"
        )

    # 3. 可选：对 TopLayer / BottomLayer 的 Vout_6V 铺铜重铺（含刚改网的 NetJP 铺铜与 32 份连接片）
    repoured = 0
    if repour_target:
        try:
            pg = br.tool("pcb_get_polygons", {}) or {}
            indices = [
                int(p["index"])
                for p in (pg.get("polygons") or [])
                if str(p.get("net") or "").lower() == resolved_target.lower()
                and str(p.get("layer") or "") in ("TopLayer", "BottomLayer")
                and p.get("index") is not None
            ]
            if indices:
                br.tool("pcb_repour_polygons", {
                    "indices": indices,
                    "clean_first": True,
                    "timeout": 180,
                })
                repoured = len(indices)
                logs.append(f"✓ [3/3] 已重铺顶/底层 {resolved_target} 铺铜：{repoured} 份")
        except Exception as exc:
            logs.append(f"⚠ Repour 提示：{exc}")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    elapsed = round(time.time() - t0, 2)
    logs.append(f"第四步执行完成（耗时 {elapsed} s）")

    return {
        "ok": True,
        "target_net": resolved_target,
        "delete_net": resolved_delete,
        "jp_vias_updated": jp_vias_updated,
        "jp_polys_updated": jp_polys_updated,
        "del_pads": del_pads,
        "del_vias": del_vias,
        "del_polys": del_polys,
        "del_total": del_pads + del_vias + del_polys,
        "repoured": repoured,
        "seconds": elapsed,
        "logs": logs,
    }


# ==================================================================== 第五步：清理多余网络（仅保留指定网络）

DEFAULT_KEEP_NETS = ["Vout_6V", "SWA", "SWB", "SGND"]


def _parse_keep_nets(keep_nets: Any) -> list[str]:
    if isinstance(keep_nets, str):
        raw = [s.strip() for s in keep_nets.replace("，", ",").replace("\n", ",").replace(";", ",").split(",")]
        out = [s for s in raw if s]
    elif isinstance(keep_nets, (list, tuple)):
        out = [str(s).strip() for s in keep_nets if str(s).strip()]
    else:
        out = []
    return out or list(DEFAULT_KEEP_NETS)


def _count_objects_by_net(br) -> dict[str, int]:
    """统计每个网络上当前挂载的铜皮/过孔/走线/焊盘对象总数。"""
    counts: dict[str, int] = {}
    cu, _ = br.read_copper_all("polygon,via,track,arc,fill,region", page_size=25000)
    for o in cu:
        nm = str(o.get("net") or "")
        if nm:
            counts[nm] = counts.get(nm, 0) + 1
    try:
        pq = br.tool("obj_query", {
            "object_type": "ePadObject",
            "scope": "active_doc",
            "properties": "Net",
            "filter": "",
            "limit": 0,
        }) or {}
        for o in (pq.get("objects") or []):
            nm = str(o.get("Net") or "")
            if nm:
                counts[nm] = counts.get(nm, 0) + 1
    except Exception:
        pass
    return counts


def step5_scan(keep_nets: Any = None) -> dict[str, Any]:
    """第五步只读扫描：扫描板上所有网络，区分保留网络与待删除网络。"""
    t0 = time.time()
    wanted = _parse_keep_nets(keep_nets)
    wanted_low = {n.lower() for n in wanted}

    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)

    nets_res = br.tool("pcb_get_nets", {}) or {}
    all_nets = sorted(list(nets_res.get("nets") or []))
    obj_counts = _count_objects_by_net(br)

    kept_rows: list[dict[str, Any]] = []
    delete_rows: list[dict[str, Any]] = []
    found_low: set[str] = set()

    for n in all_nets:
        cnt = int(obj_counts.get(n, 0))
        if n.lower() in wanted_low:
            found_low.add(n.lower())
            kept_rows.append({"net": n, "objects": cnt, "action": "保留"})
        else:
            delete_rows.append({
                "net": n,
                "objects": cnt,
                "has_comma": "," in n,
                "action": "待删除",
            })

    # 待删除列表里把仍挂着铜皮对象的排最前面，方便一眼排查
    delete_rows.sort(key=lambda r: (-r["objects"], r["net"]))
    missing_keep = [n for n in wanted if n.lower() not in found_low]
    delete_with_obj = sum(1 for r in delete_rows if r["objects"] > 0)

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"第五步扫描完成（耗时 {elapsed} s，文档：{doc or '当前 PCB'}）",
        f"  板上网络总数：{len(all_nets)} 个 | 保留：{len(kept_rows)} 个（{', '.join(r['net'] for r in kept_rows) or '无'}） | 待删除：{len(delete_rows)} 个",
        f"  待删除网络中：空网络 {len(delete_rows) - delete_with_obj} 个，仍关联铜皮/焊盘对象 {delete_with_obj} 个",
    ]
    if missing_keep:
        logs.append(f"  ⚠ 保留列表中以下网络未在板上找到：{', '.join(missing_keep)}")

    return {
        "ok": True,
        "doc": doc,
        "seconds": elapsed,
        "keep_requested": wanted,
        "missing_keep": missing_keep,
        "summary": {
            "total": len(all_nets),
            "keep": len(kept_rows),
            "delete": len(delete_rows),
            "delete_empty": len(delete_rows) - delete_with_obj,
            "delete_with_objects": delete_with_obj,
        },
        "kept": kept_rows,
        "to_delete": delete_rows,
        "logs": logs,
    }


def step5_apply(keep_nets: Any = None, force: bool = True) -> dict[str, Any]:
    """执行第五步：删除除保留名单外的所有网络。"""
    t0 = time.time()
    wanted = _parse_keep_nets(keep_nets)
    wanted_low = {n.lower() for n in wanted}

    br = bridge_service.get_bridge()
    _claim_active(br)
    logs: list[str] = []

    nets_res = br.tool("pcb_get_nets", {}) or {}
    all_nets = sorted(list(nets_res.get("nets") or []))
    to_delete = [n for n in all_nets if n.lower() not in wanted_low]

    if not to_delete:
        return {
            "ok": True,
            "deleted": 0,
            "skipped_connected": 0,
            "skipped_nets": [],
            "remaining_nets": all_nets,
            "seconds": round(time.time() - t0, 2),
            "logs": [f"板上仅剩保留网络（{', '.join(all_nets)}），无需删除。"],
        }

    comma_nets = [n for n in to_delete if "," in n]
    safe_nets = [n for n in to_delete if "," not in n]

    total_deleted = 0
    total_skipped = 0
    skipped_nets: list[str] = []
    errors: list[str] = []

    chunk_size = 50
    for i in range(0, len(safe_nets), chunk_size):
        chunk = safe_nets[i:i + chunk_size]
        res = br.tool("pcb_delete_net", {"nets": chunk, "force": bool(force)}) or {}
        if res.get("ok") is False or res.get("error"):
            errors.append(str(res.get("reason") or res.get("error") or res))
            continue
        total_deleted += int(res.get("deleted") or 0)
        total_skipped += int(res.get("skipped_connected") or 0)
        for sn in (res.get("skipped_nets") or []):
            skipped_nets.append(str(sn))

    if comma_nets:
        errors.append(f"含逗号的网络名无法经接口批量删除：{', '.join(comma_nets)}")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    after_res = br.tool("pcb_get_nets", {}) or {}
    remaining_nets = sorted(list(after_res.get("nets") or []))

    elapsed = round(time.time() - t0, 2)
    logs.append(
        f"✓ 清理多余网络完成：计划删除 {len(to_delete)} 个，实际删除 {total_deleted} 个"
        + (f"，跳过仍连有对象 {total_skipped} 个" if total_skipped else "")
    )
    logs.append(f"  当前板上剩余网络（{len(remaining_nets)} 个）：{', '.join(remaining_nets) or '无'}")
    if errors:
        logs.append(f"⚠ 提示：{'; '.join(errors)}")
    logs.append(f"第五步执行完成（耗时 {elapsed} s）")

    return {
        "ok": True,
        "deleted": total_deleted,
        "skipped_connected": total_skipped,
        "skipped_nets": skipped_nets,
        "remaining_nets": remaining_nets,
        "errors": errors,
        "seconds": elapsed,
        "logs": logs,
    }


# ==================================================================== 第六步：8 组磁芯外形丝印框放置 SGND 过孔

DEFAULT_S6_NET = "SGND"
DEFAULT_S6_SIZE_MIL = 15.748       # 0.40 mm
DEFAULT_S6_HOLE_MIL = 11.811       # 0.30 mm
DEFAULT_S6_LOW_LAYER = "MidLayer1"
DEFAULT_S6_HIGH_LAYER = "MidLayer16"
DEFAULT_S6_SLOT_DX_MIL = 8.0295    # 相对下磁芯孔左下角 X 偏移
DEFAULT_S6_SLOT_DY_MIL = 9.0125    # 相对下磁芯孔左下角 Y 偏移
DEFAULT_S6_FRAME_DX_MIL = 126.02   # 无磁芯孔时相对 512x679 丝印框左下角 X 偏移
DEFAULT_S6_FRAME_DY_MIL = 9.0125   # 无磁芯孔时相对 512x679 丝印框左下角 Y 偏移


def _merged_span(intervals: list[tuple[float, float]]) -> float:
    if not intervals:
        return 0.0
    ivs = sorted((min(a, b), max(a, b)) for a, b in intervals)
    total = 0.0
    cur_s, cur_e = ivs[0]
    for s, e in ivs[1:]:
        if s <= cur_e + 1.0:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def _is_rect_frame(
    g: list[tuple[float, float, float, float]],
    bl: float,
    bb: float,
    br_x: float,
    bt: float,
    side_tol: float = 5.0,
) -> bool:
    """判断连通线段簇是否为矩形丝印框（容忍微短倒角边、共线拆边或缺失单边）。"""
    w, h = br_x - bl, bt - bb
    if w <= 0.0 or h <= 0.0 or len(g) < 3 or len(g) > 24:
        return False
    left_ivs: list[tuple[float, float]] = []
    right_ivs: list[tuple[float, float]] = []
    bot_ivs: list[tuple[float, float]] = []
    top_ivs: list[tuple[float, float]] = []
    total_len = 0.0
    border_len = 0.0
    for x1, y1, x2, y2 in g:
        seg_len = math.hypot(x2 - x1, y2 - y1)
        total_len += seg_len
        on_border = False
        if abs(x1 - bl) <= side_tol and abs(x2 - bl) <= side_tol:
            left_ivs.append((y1, y2))
            on_border = True
        elif abs(x1 - br_x) <= side_tol and abs(x2 - br_x) <= side_tol:
            right_ivs.append((y1, y2))
            on_border = True
        elif abs(y1 - bb) <= side_tol and abs(y2 - bb) <= side_tol:
            bot_ivs.append((x1, x2))
            on_border = True
        elif abs(y1 - bt) <= side_tol and abs(y2 - bt) <= side_tol:
            top_ivs.append((x1, x2))
            on_border = True
        if on_border:
            border_len += seg_len
    sides = sum((
        _merged_span(left_ivs) >= 0.5 * h,
        _merged_span(right_ivs) >= 0.5 * h,
        _merged_span(bot_ivs) >= 0.5 * w,
        _merged_span(top_ivs) >= 0.5 * w,
    ))
    return sides >= 3 and total_len > 0.0 and border_len >= 0.7 * total_len


def _detect_core_silkscreen_frames(br, layer: str = "TopOverlay") -> list[dict[str, Any]]:
    """从指定丝印层（默认 TopOverlay）识别 8 组磁芯外形封闭丝印框，并关联对应的下磁芯孔 Cutout。"""
    tq = br.tool("obj_query", {
        "object_type": "eTrackObject",
        "scope": "active_doc",
        "properties": "Layer,X1,Y1,X2,Y2,Width",
        "filter": f"InComponent=false|InPolygon=false|Layer={layer}",
        "limit": 3000,
    }) or {}
    tracks = list(tq.get("objects") or [])

    segs: list[tuple[float, float, float, float]] = []
    for t in tracks:
        x1, y1 = _f(t.get("X1"), float("nan")), _f(t.get("Y1"), float("nan"))
        x2, y2 = _f(t.get("X2"), float("nan")), _f(t.get("Y2"), float("nan"))
        if any(v != v for v in (x1, y1, x2, y2)):
            continue
        segs.append((x1, y1, x2, y2))

    # 端点连通分量聚类（容差 5 mil）
    n = len(segs)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    for i in range(n):
        ax1, ay1, ax2, ay2 = segs[i]
        for j in range(i + 1, n):
            bx1, by1, bx2, by2 = segs[j]
            if (
                min(
                    abs(ax1 - bx1) + abs(ay1 - by1),
                    abs(ax1 - bx2) + abs(ay1 - by2),
                    abs(ax2 - bx1) + abs(ay2 - by1),
                    abs(ax2 - bx2) + abs(ay2 - by2),
                )
                < 5.0
            ):
                union(i, j)

    comps: dict[int, list[tuple[float, float, float, float]]] = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(segs[i])

    # 筛选矩形丝印框（宽约 450..560 mil，高约 600..760 mil，对应 512×615~679 mil 磁芯外形框；
    # 兼容带微短倒角边/拆边/缺失单边等非严格 4 条线段的情况）
    core_frames: list[dict[str, Any]] = []
    outer_candidates: list[dict[str, Any]] = []
    for g in comps.values():
        xs = [s[0] for s in g] + [s[2] for s in g]
        ys = [s[1] for s in g] + [s[3] for s in g]
        bl, br_x, bb, bt = min(xs), max(xs), min(ys), max(ys)
        w, h = br_x - bl, bt - bb
        if not _is_rect_frame(g, bl, bb, br_x, bt):
            continue
        item = {
            "bl": bl, "bb": bb, "br": br_x, "bt": bt,
            "cx": (bl + br_x) * 0.5, "cy": (bb + bt) * 0.5,
            "w": w, "h": h,
        }
        if 450.0 <= w <= 560.0 and 600.0 <= h <= 760.0:
            core_frames.append(item)
        elif 560.0 < w <= 720.0 and 600.0 <= h <= 760.0:
            outer_candidates.append(item)

    if not core_frames and outer_candidates:
        core_frames = outer_candidates

    core_frames.sort(key=lambda f: f["bl"])

    # 读取 MultiLayer 上的磁芯孔 Cutout（约 200..350 x 100..200 mil），关联到各磁芯丝印框
    rq = br.tool("obj_query", {
        "object_type": "eRegionObject",
        "scope": "active_doc",
        "properties": "Kind,Layer,Name,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "filter": "InComponent=false|InPolygon=false|Layer=MultiLayer",
        "limit": 300,
    }) or {}
    cutouts: list[dict[str, Any]] = []
    for r in (rq.get("objects") or []):
        bl = _f(r.get("BoundsLeft"), float("nan"))
        bb = _f(r.get("BoundsBottom"), float("nan"))
        br_x = _f(r.get("BoundsRight"), float("nan"))
        bt = _f(r.get("BoundsTop"), float("nan"))
        if any(v != v for v in (bl, bb, br_x, bt)):
            continue
        w, h = br_x - bl, bt - bb
        if 200.0 <= w <= 350.0 and 100.0 <= h <= 200.0:
            cutouts.append({
                "name": str(r.get("Name") or ""),
                "bl": bl, "bb": bb, "br": br_x, "bt": bt,
                "cx": (bl + br_x) * 0.5, "cy": (bb + bt) * 0.5,
                "w": w, "h": h,
            })

    for idx, fr in enumerate(core_frames, 1):
        fr["group"] = idx
        # 找到落在该丝印框 X 范围内的下侧与上侧磁芯孔
        in_x = [c for c in cutouts if abs(c["cx"] - fr["cx"]) < 100.0]
        in_x.sort(key=lambda c: c["cy"])
        fr["lower_slot"] = in_x[0] if len(in_x) >= 1 else None
        fr["upper_slot"] = in_x[-1] if len(in_x) >= 2 else None

    return core_frames


def _step6_target_xy(
    fr: dict[str, Any],
    anchor: str,
    dx_mil: float,
    dy_mil: float,
) -> tuple[float, float]:
    """根据锚点模式计算某组磁芯丝印框内过孔的目标坐标 (mil)。"""
    if anchor == "center":
        return _r4(fr["cx"] + dx_mil), _r4(fr["cy"] + dy_mil)
    if anchor == "frame_bl":
        return _r4(fr["bl"] + dx_mil), _r4(fr["bb"] + dy_mil)
    # 默认 slot_bl：优先对齐下磁芯孔左下角，无磁芯孔时按 512x679 丝印框左下角换算
    slot = fr.get("lower_slot")
    if slot:
        return _r4(slot["bl"] + dx_mil), _r4(slot["bb"] + dy_mil)
    return _r4(fr["bl"] + 118.0 + dx_mil), _r4(fr["bb"] + dy_mil)


def step6_read_selected_via(silk_layer: str = "TopOverlay", anchor: str = "slot_bl") -> dict[str, Any]:
    """从当前 PCB 中选中的单个过孔读取尺寸、层对、网络，以及相对所属磁芯丝印框/磁芯孔的偏移量。"""
    br = bridge_service.get_bridge()
    sel = br.selected_objects("ObjectId,X,Y,Size,HoleSize,Net")
    sel_vias = [o for o in (sel or []) if str(o.get("ObjectId") or "") in ("3", "eViaObject", "Via")]
    if len(sel_vias) != 1:
        raise ValueError(f"请先在 PCB 中仅选中 1 个过孔作为参考，当前选中过孔 {len(sel_vias)} 个")

    sx, sy = _f(sel_vias[0].get("X")), _f(sel_vias[0].get("Y"))
    gv = br.tool("pcb_get_vias", {}) or {}
    all_vias = list(gv.get("vias") or [])
    if not all_vias:
        raise ValueError("未能从 pcb_get_vias 读取过孔明细")
    src = min(all_vias, key=lambda v: abs(_f(v.get("x")) - sx) + abs(_f(v.get("y")) - sy))

    frames = _detect_core_silkscreen_frames(br, silk_layer or "TopOverlay")
    dx_mil = DEFAULT_S6_SLOT_DX_MIL if anchor == "slot_bl" else DEFAULT_S6_FRAME_DX_MIL
    dy_mil = DEFAULT_S6_SLOT_DY_MIL
    matched_group = None
    if frames:
        fr = min(frames, key=lambda f: abs(f["cx"] - sx) + abs(f["cy"] - sy))
        matched_group = fr["group"]
        if anchor == "center":
            dx_mil, dy_mil = _r4(sx - fr["cx"]), _r4(sy - fr["cy"])
        elif anchor == "frame_bl":
            dx_mil, dy_mil = _r4(sx - fr["bl"]), _r4(sy - fr["bb"])
        else:
            slot = fr.get("lower_slot")
            if slot:
                dx_mil, dy_mil = _r4(sx - slot["bl"]), _r4(sy - slot["bb"])
            else:
                dx_mil, dy_mil = _r4(sx - fr["bl"] - 118.0), _r4(sy - fr["bb"])

    net_name = str(src.get("net") or DEFAULT_S6_NET)
    size_mil = _r4(_f(src.get("size"), DEFAULT_S6_SIZE_MIL))
    hole_mil = _r4(_f(src.get("hole_size"), DEFAULT_S6_HOLE_MIL))
    low_layer = str(src.get("low_layer") or DEFAULT_S6_LOW_LAYER)
    high_layer = str(src.get("high_layer") or DEFAULT_S6_HIGH_LAYER)

    return {
        "ok": True,
        "net": net_name,
        "size_mil": size_mil,
        "hole_size_mil": hole_mil,
        "low_layer": low_layer,
        "high_layer": high_layer,
        "dx_mil": dx_mil,
        "dy_mil": dy_mil,
        "matched_group": matched_group,
        "logs": [
            f"已读取选中参考过孔（归属组 {matched_group or '?'}）：网络={net_name}，"
            f"尺寸={size_mil}/{hole_mil} mil（{_mm(size_mil)}/{_mm(hole_mil)} mm），"
            f"层对={low_layer}→{high_layer}，偏移=({dx_mil:+.4f}, {dy_mil:+.4f}) mil"
        ],
    }


def step6_scan(
    silk_layer: str = "TopOverlay",
    net: str = DEFAULT_S6_NET,
    size_mil: float = DEFAULT_S6_SIZE_MIL,
    hole_size_mil: float = DEFAULT_S6_HOLE_MIL,
    low_layer: str = DEFAULT_S6_LOW_LAYER,
    high_layer: str = DEFAULT_S6_HIGH_LAYER,
    anchor: str = "slot_bl",
    dx_mil: float = DEFAULT_S6_SLOT_DX_MIL,
    dy_mil: float = DEFAULT_S6_SLOT_DY_MIL,
) -> dict[str, Any]:
    """第六步只读扫描：自动识别 8 组磁芯外形丝印框并规划 8 个 SGND 过孔位置。"""
    t0 = time.time()
    silk_layer = str(silk_layer or "TopOverlay").strip() or "TopOverlay"
    anchor = str(anchor or "slot_bl").strip()
    if anchor not in ("slot_bl", "frame_bl", "center"):
        anchor = "slot_bl"

    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)
    resolved_net, net_exists, _ = _resolve_net_case(br, net or DEFAULT_S6_NET)

    frames = _detect_core_silkscreen_frames(br, silk_layer)
    if not frames:
        raise ValueError(f"未在 {silk_layer} 上识别到磁芯外形丝印框（约 512×679 mil 的封闭矩形）")

    gv = br.tool("pcb_get_vias", {}) or {}
    all_vias = list(gv.get("vias") or [])

    targets: list[dict[str, Any]] = []
    n_exists = 0
    n_pending = 0
    for fr in frames:
        tx, ty = _step6_target_xy(fr, anchor, _f(dx_mil), _f(dy_mil))
        matched_vias = [
            v for v in all_vias
            if abs(_f(v.get("x")) - tx) <= 2.0
            and abs(_f(v.get("y")) - ty) <= 2.0
            and str(v.get("net") or "").lower() == resolved_net.lower()
        ]
        exists = len(matched_vias) > 0
        if exists:
            n_exists += 1
        else:
            n_pending += 1

        slot = fr.get("lower_slot")
        targets.append({
            "group": fr["group"],
            "frame_bbox_mm": [_mm(fr["bl"]), _mm(fr["bb"]), _mm(fr["br"]), _mm(fr["bt"])],
            "frame_size_mm": [_mm(fr["w"]), _mm(fr["h"])],
            "slot_name": (slot["name"] or "(未命名磁芯孔)") if slot else "—",
            "x_mil": tx,
            "y_mil": ty,
            "x_mm": _mm(tx),
            "y_mm": _mm(ty),
            "existing_count": len(matched_vias),
            "status": "exists" if exists else "pending",
            "status_label": f"已存在 ({len(matched_vias)} 个)" if len(matched_vias) > 1 else ("已存在 (跳过)" if exists else "待放置"),
        })

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"第六步扫描完成（耗时 {elapsed} s，文档：{doc or '当前 PCB'}）",
        f"  在 {silk_layer} 识别到 {len(frames)} 组磁芯外形丝印框（约 {targets[0]['frame_size_mm'][0]} × {targets[0]['frame_size_mm'][1]} mm）",
        f"  过孔参数：网络={resolved_net}（{'存在' if net_exists else '⚠ 未找到'}），"
        f"焊盘/孔径={_r4(size_mil)}/{_r4(hole_size_mil)} mil（{_mm(size_mil)}/{_mm(hole_size_mil)} mm），层对={low_layer}→{high_layer}",
        f"  布置统计：共 {len(targets)} 处，已存在 {n_exists} 个，待放置 {n_pending} 个",
    ]

    return {
        "ok": True,
        "doc": doc,
        "seconds": elapsed,
        "silk_layer": silk_layer,
        "net": resolved_net,
        "net_exists": net_exists,
        "size_mil": _r4(size_mil),
        "hole_size_mil": _r4(hole_size_mil),
        "low_layer": low_layer,
        "high_layer": high_layer,
        "anchor": anchor,
        "dx_mil": _r4(dx_mil),
        "dy_mil": _r4(dy_mil),
        "summary": {
            "total": len(targets),
            "exists": n_exists,
            "pending": n_pending,
        },
        "targets": targets,
        "logs": logs,
    }


def step6_apply(
    silk_layer: str = "TopOverlay",
    net: str = DEFAULT_S6_NET,
    size_mil: float = DEFAULT_S6_SIZE_MIL,
    hole_size_mil: float = DEFAULT_S6_HOLE_MIL,
    low_layer: str = DEFAULT_S6_LOW_LAYER,
    high_layer: str = DEFAULT_S6_HIGH_LAYER,
    anchor: str = "slot_bl",
    dx_mil: float = DEFAULT_S6_SLOT_DX_MIL,
    dy_mil: float = DEFAULT_S6_SLOT_DY_MIL,
) -> dict[str, Any]:
    """执行第六步：在识别到的 8 组磁芯外形丝印框位置批量放置 SGND 过孔（自动跳过已存在位置）。"""
    t0 = time.time()
    sz = _f(size_mil, DEFAULT_S6_SIZE_MIL)
    hl = _f(hole_size_mil, DEFAULT_S6_HOLE_MIL)
    if hl <= 0 or sz <= hl:
        raise ValueError(f"过孔尺寸无效：焊盘外径 ({sz} mil) 必须大于孔径 ({hl} mil)")

    br = bridge_service.get_bridge()
    _claim_active(br)

    scan = step6_scan(
        silk_layer=silk_layer,
        net=net,
        size_mil=sz,
        hole_size_mil=hl,
        low_layer=low_layer,
        high_layer=high_layer,
        anchor=anchor,
        dx_mil=dx_mil,
        dy_mil=dy_mil,
    )
    if not scan["net_exists"]:
        raise ValueError(f"当前 PCB 中不存在网络 '{scan['net']}'，无法放置过孔")

    pending = [t for t in scan["targets"] if t["status"] == "pending"]
    if not pending:
        return {
            "ok": True,
            "placed": 0,
            "skipped": scan["summary"]["exists"],
            "failed": 0,
            "total": scan["summary"]["total"],
            "seconds": round(time.time() - t0, 2),
            "logs": [f"8 组磁芯位置的 {scan['net']} 过孔均已存在（共 {scan['summary']['exists']} 个），无需重复放置。"],
        }

    vias_payload = [
        {
            "x": t["x_mil"],
            "y": t["y_mil"],
            "size": sz,
            "hole_size": hl,
            "low_layer": str(low_layer or DEFAULT_S6_LOW_LAYER),
            "high_layer": str(high_layer or DEFAULT_S6_HIGH_LAYER),
            "net": scan["net"],
        }
        for t in pending
    ]
    res = br.tool("pcb_place_vias", {"vias": vias_payload}) or {}
    if res.get("error"):
        raise RuntimeError(f"放置过孔失败：{res.get('error')}")

    placed = int(res.get("placed") or 0)
    failed = int(res.get("failed") or 0)
    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"✓ 磁芯丝印框放置 {scan['net']} 过孔完成：新建 {placed} 个，跳过已有 {scan['summary']['exists']} 个"
        + (f"，失败 {failed} 个" if failed else "")
        + f"（共 {placed + scan['summary']['exists']} 个，耗时 {elapsed} s）"
    ]
    if res.get("unknown_layers"):
        logs.append(f"⚠ 未知层对：{res.get('unknown_layers')}")
    if res.get("unknown_nets"):
        logs.append(f"⚠ 未知网络：{res.get('unknown_nets')}")

    return {
        "ok": True,
        "placed": placed,
        "skipped": scan["summary"]["exists"],
        "failed": failed,
        "total": placed + scan["summary"]["exists"],
        "seconds": elapsed,
        "logs": logs,
    }


def step6_delete_existing(
    silk_layer: str = "TopOverlay",
    net: str = DEFAULT_S6_NET,
    size_mil: float = DEFAULT_S6_SIZE_MIL,
    hole_size_mil: float = DEFAULT_S6_HOLE_MIL,
    low_layer: str = DEFAULT_S6_LOW_LAYER,
    high_layer: str = DEFAULT_S6_HIGH_LAYER,
    anchor: str = "slot_bl",
    dx_mil: float = DEFAULT_S6_SLOT_DX_MIL,
    dy_mil: float = DEFAULT_S6_SLOT_DY_MIL,
) -> dict[str, Any]:
    """批量删除第六步扫描到的 8 组磁芯丝印框位置上已有的目标网络过孔。"""
    t0 = time.time()
    br = bridge_service.get_bridge()
    _claim_active(br)

    scan = step6_scan(
        silk_layer=silk_layer,
        net=net,
        size_mil=size_mil,
        hole_size_mil=hole_size_mil,
        low_layer=low_layer,
        high_layer=high_layer,
        anchor=anchor,
        dx_mil=dx_mil,
        dy_mil=dy_mil,
    )
    existing = [t for t in scan["targets"] if t["status"] == "exists"]
    if not existing:
        return {
            "ok": True,
            "deleted": 0,
            "net": scan["net"],
            "seconds": round(time.time() - t0, 2),
            "logs": [f"8 组磁芯位置没有扫描到已有的 {scan['net']} 过孔，无需删除。"],
        }

    tol = 2.0
    del_items = [
        {
            "object_type": "eViaObject",
            "scope": "active_doc",
            "filter": (
                f"Net={scan['net']}|"
                f"X>={_r4(t['x_mil'] - tol)}|X<={_r4(t['x_mil'] + tol)}|"
                f"Y>={_r4(t['y_mil'] - tol)}|Y<={_r4(t['y_mil'] + tol)}"
            ),
        }
        for t in existing
    ]
    deleted, errs = _run_delete_batch(br, del_items)
    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"✓ 已批量删除 8 组磁芯位置的 {scan['net']} 过孔：{deleted} 个（耗时 {elapsed} s）"
    ]
    if errs:
        logs.append(f"⚠ 部分提示：{'; '.join(errs[:5])}")

    return {
        "ok": True,
        "deleted": deleted,
        "net": scan["net"],
        "errors": errs[:10],
        "seconds": elapsed,
        "logs": logs,
    }


# ==================================================================== 第七步：原边并联过孔（8 个）+ 异组过孔避让挖空

DEFAULT_S7_PAIR1 = ["MidLayer3", "MidLayer11"]
DEFAULT_S7_PAIR2 = ["MidLayer6", "MidLayer14"]
DEFAULT_S7_NET_TOP = "SWA"
DEFAULT_S7_NET_BOT = "SWB"
DEFAULT_S7_SIZE_MIL = 15.748
DEFAULT_S7_HOLE_MIL = 11.811
DEFAULT_S7_LOW_LAYER = "TopLayer"
DEFAULT_S7_HIGH_LAYER = "BottomLayer"
DEFAULT_S7_X_OFFSET_MIL = 61.5
DEFAULT_S7_PITCH_MIL = 29.7
DEFAULT_S7_CLEARANCE_MIL = 20.0
DEFAULT_S7_CHAMFER_MIL = 10.0


def _parse_layer_list(val: Any, default: list[str]) -> list[str]:
    if isinstance(val, str):
        out = [s.strip() for s in val.replace("，", ",").replace(";", ",").split(",") if s.strip()]
        return out or list(default)
    if isinstance(val, (list, tuple)):
        out = [str(s).strip() for s in val if str(s).strip()]
        return out or list(default)
    return list(default)


def _clean_shapely_ring(poly, tol: float = 0.01) -> list[list[float]]:
    """提取 Shapely Polygon 外环并剔除共线冗余顶点。"""
    coords = list(poly.exterior.coords)[:-1]
    out: list[list[float]] = []
    n = len(coords)
    for i in range(n):
        p0 = coords[(i - 1) % n]
        p1 = coords[i]
        p2 = coords[(i + 1) % n]
        vx1, vy1 = p1[0] - p0[0], p1[1] - p0[1]
        vx2, vy2 = p2[0] - p1[0], p2[1] - p1[1]
        len1 = (vx1 * vx1 + vy1 * vy1) ** 0.5
        len2 = (vx2 * vx2 + vy2 * vy2) ** 0.5
        if len1 < 1e-4 or len2 < 1e-4:
            continue
        cross = abs(vx1 * vy2 - vy1 * vx2) / max(len1, len2)
        if cross < tol and (vx1 * vx2 + vy1 * vy2) > 0:
            continue
        out.append([_r4(p1[0]), _r4(p1[1])])
    return out


def _build_chamfered_u_notch(
    vx: float,
    vy_lo: float,
    vy_hi: float,
    clearance: float,
    chamfer: float,
    y_edge: float,
    open_side: str,
):
    """构造开口朝向 tab 边界（bottom 或 top）且内角 45° 倒角的 U 形挖空多边形。"""
    from shapely.geometry import Polygon

    x_l = vx - clearance
    x_r = vx + clearance
    ch = max(0.0, min(chamfer, clearance * 0.65))
    mouth_ch = min(5.0, ch * 0.5)

    if open_side == "bottom":
        y_cut = vy_hi + clearance
        y_open = y_edge - 12.0
        pts = [
            (x_l - mouth_ch, y_open),
            (x_r + mouth_ch, y_open),
            (x_r + mouth_ch, y_edge),
            (x_r, y_edge + mouth_ch),
            (x_r, y_cut - ch),
            (x_r - ch, y_cut),
            (x_l + ch, y_cut),
            (x_l, y_cut - ch),
            (x_l, y_edge + mouth_ch),
            (x_l - mouth_ch, y_edge),
        ]
    else:
        y_cut = vy_lo - clearance
        y_open = y_edge + 12.0
        pts = [
            (x_l - mouth_ch, y_open),
            (x_l - mouth_ch, y_edge),
            (x_l, y_edge - mouth_ch),
            (x_l, y_cut + ch),
            (x_l + ch, y_cut),
            (x_r - ch, y_cut),
            (x_r, y_cut + ch),
            (x_r, y_edge - mouth_ch),
            (x_r + mouth_ch, y_edge),
            (x_r + mouth_ch, y_open),
        ]
    return Polygon(pts).buffer(0)


def _step7_collect_plan(
    br,
    pair1_layers: list[str],
    pair2_layers: list[str],
    net_top: str,
    net_bot: str,
    x_offset_mil: float,
    via_pitch_mil: float,
    clearance_mil: float,
    chamfer_mil: float,
) -> dict[str, Any]:
    """扫描 8 块原边并联绕组铺铜，自动计算左端 8 个并联过孔坐标及各层避让挖空计划。"""
    from shapely.geometry import Point, Polygon

    resolved_top, top_ok, _ = _resolve_net_case(br, net_top)
    resolved_bot, bot_ok, _ = _resolve_net_case(br, net_bot)
    if not top_ok or not bot_ok:
        missing = [n for n, ok in ((resolved_top, top_ok), (resolved_bot, bot_ok)) if not ok]
        raise ValueError(f"当前 PCB 未找到原边网络：{', '.join(missing)}")

    all_target_layers = list(dict.fromkeys(pair1_layers + pair2_layers))
    pair1_set = set(pair1_layers)
    pair2_set = set(pair2_layers)

    cu, per = br.read_copper_all("polygon", page_size=25000)
    polys_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for c in cu:
        ly = str(c.get("layer") or "")
        net = str(c.get("net") or "")
        if ly not in all_target_layers:
            continue
        if net.lower() == resolved_top.lower():
            net_norm = resolved_top
        elif net.lower() == resolved_bot.lower():
            net_norm = resolved_bot
        else:
            continue
        pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (c.get("pts") or []) if len(p) >= 2]
        if len(pts) < 3:
            continue
        polys_by_key[(ly, net_norm)] = {
            "layer": ly,
            "net": net_norm,
            "name": str(c.get("name") or f"{ly}_{net_norm}"),
            "pts": pts,
            "pair": "pair1" if ly in pair1_set else "pair2",
        }

    expected_count = len(all_target_layers) * 2
    if len(polys_by_key) < expected_count:
        missing_pairs = [
            f"{ly}/{nt}"
            for ly in all_target_layers
            for nt in (resolved_top, resolved_bot)
            if (ly, nt) not in polys_by_key
        ]
        raise ValueError(
            f"原边并联层铺铜不完整（期望 {expected_count} 块，实测 {len(polys_by_key)} 块，缺少：{', '.join(missing_pairs)}）"
        )

    # 识别上下两个原边网络左端连接耳（Left Terminal Tab）范围
    tabs: dict[str, dict[str, float]] = {}
    for nt in (resolved_top, resolved_bot):
        net_polys = [v for (_, k_net), v in polys_by_key.items() if k_net == nt]
        x_left = min(p[0] for item in net_polys for p in item["pts"])
        # 取左端 120 mil 范围内的全部顶点，确定连接耳的精确上下边
        left_ys = [p[1] for item in net_polys for p in item["pts"] if p[0] <= x_left + 120.0]
        if not left_ys:
            raise ValueError(f"未能识别 {nt} 铺铜左端连接耳")
        y_bot = min(left_ys)
        y_top = max(left_ys)
        tabs[nt] = {
            "x_left": x_left,
            "y_bot": y_bot,
            "y_top": y_top,
            "height": y_top - y_bot,
            "y_mid": (y_bot + y_top) * 0.5,
        }

    # 确认上下排顺序（top_net 在上方，bot_net 在下方）
    top_is_upper = tabs[resolved_top]["y_mid"] >= tabs[resolved_bot]["y_mid"]

    # 计算 8 个并联过孔目标坐标：
    # - 并联层组 1 (L3/L11)：走外侧半区（远离板中心）
    # - 并联层组 2 (L6/L14)：走内侧半区（靠近板中心）
    vias_plan: list[dict[str, Any]] = []
    half_pitch = via_pitch_mil * 0.5

    def _add_pair_vias(nt: str, pair_id: str, pair_label: str, is_outer: bool, is_upper_net: bool):
        tb = tabs[nt]
        vx = _r4(tb["x_left"] + x_offset_mil)
        h = tb["height"]
        # 外侧半区中心距外边 0.23*H，内侧半区中心距内边 0.23*H（上下完全镜像对称）
        if is_upper_net:
            if is_outer:
                yc = tb["y_top"] - 0.23 * h
                open_side = "top"
                y_edge = tb["y_top"]
            else:
                yc = tb["y_bot"] + 0.23 * h
                open_side = "bottom"
                y_edge = tb["y_bot"]
        else:
            if is_outer:
                yc = tb["y_bot"] + 0.23 * h
                open_side = "bottom"
                y_edge = tb["y_bot"]
            else:
                yc = tb["y_top"] - 0.23 * h
                open_side = "top"
                y_edge = tb["y_top"]

        y1 = _r4(yc - half_pitch)
        y2 = _r4(yc + half_pitch)
        for vy in (y2, y1):
            vias_plan.append({
                "seq": len(vias_plan) + 1,
                "net": nt,
                "pair": pair_id,
                "pair_label": pair_label,
                "x_mil": vx,
                "y_mil": vy,
                "x_mm": _mm(vx),
                "y_mm": _mm(vy),
                "open_side": open_side,
                "y_edge": y_edge,
            })

    p1_label = "+".join(pair1_layers)
    p2_label = "+".join(pair2_layers)
    _add_pair_vias(resolved_top, "pair1", p1_label, is_outer=True,  is_upper_net=top_is_upper)
    _add_pair_vias(resolved_top, "pair2", p2_label, is_outer=False, is_upper_net=top_is_upper)
    _add_pair_vias(resolved_bot, "pair2", p2_label, is_outer=False, is_upper_net=not top_is_upper)
    _add_pair_vias(resolved_bot, "pair1", p1_label, is_outer=True,  is_upper_net=not top_is_upper)

    # 检测已有过孔
    gv = br.tool("pcb_get_vias", {}) or {}
    all_vias = list(gv.get("vias") or [])
    for vp in vias_plan:
        exists = any(
            abs(_f(v.get("x")) - vp["x_mil"]) <= 3.0
            and abs(_f(v.get("y")) - vp["y_mil"]) <= 3.0
            and str(v.get("net") or "").lower() == vp["net"].lower()
            for v in all_vias
        )
        vp["status"] = "exists" if exists else "pending"
        vp["status_label"] = "已存在 (跳过)" if exists else "待放置"

    # 为全部 8 块铺铜计算异组过孔避让挖空
    cut_plan: list[dict[str, Any]] = []
    for nt in (resolved_top, resolved_bot):
        for ly in all_target_layers:
            item = polys_by_key[(ly, nt)]
            pair_id = item["pair"]
            other_pair = "pair2" if pair_id == "pair1" else "pair1"

            own_vias = [v for v in vias_plan if v["net"] == nt and v["pair"] == pair_id]
            other_vias = [v for v in vias_plan if v["net"] == nt and v["pair"] == other_pair]

            orig_poly = Polygon(item["pts"]).buffer(0)
            if orig_poly.geom_type != "Polygon":
                raise ValueError(f"{ly}/{nt} 铺铜轮廓异常（{orig_poly.geom_type}）")

            # 检查异组过孔是否目前仍落在铜内或距铜边不足 clearance
            need_cut = False
            for ov in other_vias:
                pt = Point(ov["x_mil"], ov["y_mil"])
                if orig_poly.contains(pt) or orig_poly.exterior.distance(pt) < (clearance_mil - 1.5):
                    need_cut = True
                    break

            ov_x = other_vias[0]["x_mil"]
            ov_ylo = min(v["y_mil"] for v in other_vias)
            ov_yhi = max(v["y_mil"] for v in other_vias)
            notch = _build_chamfered_u_notch(
                ov_x,
                ov_ylo,
                ov_yhi,
                clearance_mil,
                chamfer_mil,
                other_vias[0]["y_edge"],
                other_vias[0]["open_side"],
            )
            cut_poly = orig_poly.difference(notch)
            if cut_poly.geom_type != "Polygon" or len(cut_poly.interiors) > 0:
                raise ValueError(
                    f"{ly}/{nt} 避让挖空后几何非法（{cut_poly.geom_type}，内孔数 {len(getattr(cut_poly, 'interiors', []))}），请调小挖空半径"
                )
            # 校验本组过孔仍在铜内，异组过孔在铜外
            own_ok = all(cut_poly.contains(Point(v["x_mil"], v["y_mil"])) for v in own_vias)
            other_out = all(not cut_poly.contains(Point(v["x_mil"], v["y_mil"])) for v in other_vias)
            if not own_ok or not other_out:
                raise ValueError(f"{ly}/{nt} 挖空校验失败（本组在铜内={own_ok}，异组已避让={other_out}）")

            new_pts = _clean_shapely_ring(cut_poly)
            cut_area_mm2 = round((orig_poly.area - cut_poly.area) * (MIL_TO_MM ** 2), 3)
            cut_plan.append({
                "layer": ly,
                "net": nt,
                "name": item["name"],
                "pair": pair_id,
                "pair_label": p1_label if pair_id == "pair1" else p2_label,
                "avoid_label": p2_label if pair_id == "pair1" else p1_label,
                "open_side": "下边开口" if other_vias[0]["open_side"] == "bottom" else "上边开口",
                "orig_vertices": len(item["pts"]),
                "new_vertices": len(new_pts),
                "cut_area_mm2": cut_area_mm2,
                "need_cut": need_cut,
                "status": "pending" if need_cut else "already_cut",
                "status_label": "待挖空" if need_cut else "已避让 (跳过)",
                "new_pts": new_pts,
            })

    return {
        "resolved_top": resolved_top,
        "resolved_bot": resolved_bot,
        "pair1_layers": pair1_layers,
        "pair2_layers": pair2_layers,
        "tabs": tabs,
        "vias_plan": vias_plan,
        "cut_plan": cut_plan,
    }


def step7_scan(
    pair1_layers: Any = None,
    pair2_layers: Any = None,
    net_top: str = DEFAULT_S7_NET_TOP,
    net_bot: str = DEFAULT_S7_NET_BOT,
    size_mil: float = DEFAULT_S7_SIZE_MIL,
    hole_size_mil: float = DEFAULT_S7_HOLE_MIL,
    low_layer: str = DEFAULT_S7_LOW_LAYER,
    high_layer: str = DEFAULT_S7_HIGH_LAYER,
    x_offset_mil: float = DEFAULT_S7_X_OFFSET_MIL,
    via_pitch_mil: float = DEFAULT_S7_PITCH_MIL,
    clearance_mil: float = DEFAULT_S7_CLEARANCE_MIL,
    chamfer_mil: float = DEFAULT_S7_CHAMFER_MIL,
) -> dict[str, Any]:
    """第七步只读扫描：预览 8 个原边并联过孔位置及 8 块绕组铺铜的异组过孔避让挖空方案。"""
    t0 = time.time()
    p1 = _parse_layer_list(pair1_layers, DEFAULT_S7_PAIR1)
    p2 = _parse_layer_list(pair2_layers, DEFAULT_S7_PAIR2)

    br = bridge_service.get_bridge()
    doc = _active_doc_name(br)
    plan = _step7_collect_plan(
        br, p1, p2, net_top or DEFAULT_S7_NET_TOP, net_bot or DEFAULT_S7_NET_BOT,
        _f(x_offset_mil, DEFAULT_S7_X_OFFSET_MIL),
        _f(via_pitch_mil, DEFAULT_S7_PITCH_MIL),
        _f(clearance_mil, DEFAULT_S7_CLEARANCE_MIL),
        _f(chamfer_mil, DEFAULT_S7_CHAMFER_MIL),
    )

    vias = plan["vias_plan"]
    cuts = plan["cut_plan"]
    v_pending = sum(1 for v in vias if v["status"] == "pending")
    v_exists = len(vias) - v_pending
    c_pending = sum(1 for c in cuts if c["need_cut"])
    c_exists = len(cuts) - c_pending

    elapsed = round(time.time() - t0, 2)
    logs = [
        f"第七步扫描完成（耗时 {elapsed} s，文档：{doc or '当前 PCB'}）",
        f"  并联层组：组1={'+'.join(p1)}（外侧），组2={'+'.join(p2)}（内侧） | 网络：{plan['resolved_top']} / {plan['resolved_bot']}",
        f"  过孔规划：共 {len(vias)} 个（待放置 {v_pending} 个，已有 {v_exists} 个），尺寸 {_r4(size_mil)}/{_r4(hole_size_mil)} mil（{low_layer}→{high_layer}）",
        f"  避让挖空：共 {len(cuts)} 块铺铜（待挖空 {c_pending} 块，已避让 {c_exists} 块），过孔中心避让距离 {_r4(clearance_mil)} mil（倒角 {_r4(chamfer_mil)} mil）",
    ]

    return {
        "ok": True,
        "doc": doc,
        "seconds": elapsed,
        "summary": {
            "vias_total": len(vias),
            "vias_pending": v_pending,
            "vias_exists": v_exists,
            "cuts_total": len(cuts),
            "cuts_pending": c_pending,
            "cuts_exists": c_exists,
        },
        "vias": vias,
        "cuts": [{k: v for k, v in c.items() if k != "new_pts"} for c in cuts],
        "logs": logs,
    }


def step7_apply(
    pair1_layers: Any = None,
    pair2_layers: Any = None,
    net_top: str = DEFAULT_S7_NET_TOP,
    net_bot: str = DEFAULT_S7_NET_BOT,
    size_mil: float = DEFAULT_S7_SIZE_MIL,
    hole_size_mil: float = DEFAULT_S7_HOLE_MIL,
    low_layer: str = DEFAULT_S7_LOW_LAYER,
    high_layer: str = DEFAULT_S7_HIGH_LAYER,
    x_offset_mil: float = DEFAULT_S7_X_OFFSET_MIL,
    via_pitch_mil: float = DEFAULT_S7_PITCH_MIL,
    clearance_mil: float = DEFAULT_S7_CLEARANCE_MIL,
    chamfer_mil: float = DEFAULT_S7_CHAMFER_MIL,
    repour: bool = True,
) -> dict[str, Any]:
    """执行第七步：① 打上 8 个原边并联过孔 → ② 挖去各层不属于自己并联层组过孔的铜 → ③ 重铺 8 块原边铺铜。"""
    t0 = time.time()
    sz = _f(size_mil, DEFAULT_S7_SIZE_MIL)
    hl = _f(hole_size_mil, DEFAULT_S7_HOLE_MIL)
    if hl <= 0 or sz <= hl:
        raise ValueError(f"过孔尺寸无效：焊盘外径 ({sz} mil) 必须大于孔径 ({hl} mil)")

    p1 = _parse_layer_list(pair1_layers, DEFAULT_S7_PAIR1)
    p2 = _parse_layer_list(pair2_layers, DEFAULT_S7_PAIR2)

    br = bridge_service.get_bridge()
    _claim_active(br)
    plan = _step7_collect_plan(
        br, p1, p2, net_top or DEFAULT_S7_NET_TOP, net_bot or DEFAULT_S7_NET_BOT,
        _f(x_offset_mil, DEFAULT_S7_X_OFFSET_MIL),
        _f(via_pitch_mil, DEFAULT_S7_PITCH_MIL),
        _f(clearance_mil, DEFAULT_S7_CLEARANCE_MIL),
        _f(chamfer_mil, DEFAULT_S7_CHAMFER_MIL),
    )

    logs: list[str] = []

    # 1. 打上 8 个并联过孔（跳过已存在的）
    pending_vias = [v for v in plan["vias_plan"] if v["status"] == "pending"]
    vias_placed = 0
    vias_skipped = len(plan["vias_plan"]) - len(pending_vias)
    if pending_vias:
        payload = [
            {
                "x": v["x_mil"],
                "y": v["y_mil"],
                "size": sz,
                "hole_size": hl,
                "low_layer": str(low_layer or DEFAULT_S7_LOW_LAYER),
                "high_layer": str(high_layer or DEFAULT_S7_HIGH_LAYER),
                "net": v["net"],
            }
            for v in pending_vias
        ]
        vr = br.tool("pcb_place_vias", {"vias": payload}) or {}
        if vr.get("error"):
            raise RuntimeError(f"放置原边并联过孔失败：{vr.get('error')}")
        vias_placed = int(vr.get("placed") or 0)
    logs.append(f"✓ [1/3] 原边并联过孔：新建 {vias_placed} 个，跳过已有 {vias_skipped} 个（共 {vias_placed + vias_skipped} 个）")

    # 2. 对需要避让的铺铜重建为带 U 形倒角挖空的新轮廓
    pending_cuts = [c for c in plan["cut_plan"] if c["need_cut"]]
    cuts_applied = 0
    cuts_skipped = len(plan["cut_plan"]) - len(pending_cuts)
    updated_keys: set[tuple[str, str]] = set()
    if pending_cuts:
        del_items = [
            {
                "object_type": "polygon",
                "scope": "active_doc",
                "filter": f"Layer={c['layer']}|Net={c['net']}",
            }
            for c in pending_cuts
        ]
        _run_delete_batch(br, del_items)

        place_tasks = [
            {
                "points": c["new_pts"],
                "net": c["net"],
                "layer": c["layer"],
                "name": c["name"],
                "pour_over": True,
                "remove_dead": False,
                "pour": False,
            }
            for c in pending_cuts
        ]
        replies = br.tool_items("pcb_place_polygon", place_tasks, chunk_size=20)
        for c, r in zip(pending_cuts, replies):
            if isinstance(r, dict) and (r.get("placed") or r.get("success")):
                cuts_applied += 1
                updated_keys.add((c["layer"], c["net"]))
            else:
                logs.append(f"❌ {c['layer']}/{c['net']} 挖空重建失败：{r}")
        if updated_keys:
            # 强制设为 PourOver=2（Pour Over Same Net Polygons Only）
            po_items = [
                {
                    "object_type": "polygon",
                    "scope": "active_doc",
                    "filter": f"Layer={ly}|Net={nt}",
                    "set": "PourOver=2",
                }
                for ly, nt in sorted(updated_keys)
            ]
            br.tool("obj_modify", {"items": po_items})
    logs.append(f"✓ [2/3] 异组过孔避让挖空：重建 {cuts_applied} 块铺铜（已设为 Pour Over Same Net Polygons Only），跳过已避让 {cuts_skipped} 块")

    # 3. 重铺受影响的 8 块原边铺铜
    repoured = 0
    if repour and (updated_keys or vias_placed > 0):
        target_layers = set(p1 + p2)
        target_nets_low = {plan["resolved_top"].lower(), plan["resolved_bot"].lower()}
        pg = br.tool("pcb_get_polygons", {}) or {}
        indices = [
            int(p["index"])
            for p in (pg.get("polygons") or [])
            if str(p.get("layer") or "") in target_layers
            and str(p.get("net") or "").lower() in target_nets_low
            and p.get("index") is not None
        ]
        if indices:
            br.tool("pcb_repour_polygons", {"indices": indices, "clean_first": True, "timeout": 300})
            repoured = len(indices)
            logs.append(f"✓ [3/3] 已重铺原边并联绕组铺铜：{repoured} 块")

    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    elapsed = round(time.time() - t0, 2)
    logs.append(f"第七步执行完成（耗时 {elapsed} s）")

    return {
        "ok": True,
        "vias_placed": vias_placed,
        "vias_skipped": vias_skipped,
        "cuts_applied": cuts_applied,
        "cuts_skipped": cuts_skipped,
        "repoured": repoured,
        "seconds": elapsed,
        "logs": logs,
    }


def step7_reset(
    pair1_layers: Any = None,
    pair2_layers: Any = None,
    net_top: str = DEFAULT_S7_NET_TOP,
    net_bot: str = DEFAULT_S7_NET_BOT,
    repour: bool = True,
) -> dict[str, Any]:
    """还原第七步：删除左端 8 个原边并联过孔，并将 8 块原边铺铜左端的避让挖空填平。"""
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union

    t0 = time.time()
    p1 = _parse_layer_list(pair1_layers, DEFAULT_S7_PAIR1)
    p2 = _parse_layer_list(pair2_layers, DEFAULT_S7_PAIR2)
    target_layers = list(dict.fromkeys(p1 + p2))

    br = bridge_service.get_bridge()
    _claim_active(br)
    resolved_top, _, _ = _resolve_net_case(br, net_top or DEFAULT_S7_NET_TOP)
    resolved_bot, _, _ = _resolve_net_case(br, net_bot or DEFAULT_S7_NET_BOT)

    cu, per = br.read_copper_all("polygon", page_size=25000)
    polys = []
    for c in cu:
        ly = str(c.get("layer") or "")
        net = str(c.get("net") or "")
        if ly in target_layers and net.lower() in (resolved_top.lower(), resolved_bot.lower()):
            pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (c.get("pts") or []) if len(p) >= 2]
            if len(pts) >= 3:
                polys.append({
                    "layer": ly,
                    "net": resolved_top if net.lower() == resolved_top.lower() else resolved_bot,
                    "name": str(c.get("name") or f"{ly}_{net}"),
                    "pts": pts,
                })

    if not polys:
        raise ValueError("未找到原边并联绕组铺铜")

    # 计算每个网络左端连接耳范围
    del_via_items = []
    tabs: dict[str, tuple[float, float, float]] = {}
    for nt in (resolved_top, resolved_bot):
        np_list = [p for p in polys if p["net"] == nt]
        if not np_list:
            continue
        x_left = min(pt[0] for item in np_list for pt in item["pts"])
        left_ys = [pt[1] for item in np_list for pt in item["pts"] if pt[0] <= x_left + 120.0]
        yb, yt = min(left_ys), max(left_ys)
        tabs[nt] = (x_left, yb, yt)
        del_via_items.append({
            "object_type": "eViaObject",
            "scope": "active_doc",
            "filter": f"Net={nt}|X>={_r4(x_left)}|X<={_r4(x_left + 120.0)}|Y>={_r4(yb - 10.0)}|Y<={_r4(yt + 10.0)}",
        })

    vias_deleted, _ = _run_delete_batch(br, del_via_items)

    # 填平每块铺铜左端的挖空
    del_poly_items = []
    place_tasks = []
    filled_count = 0
    for item in polys:
        x_left, yb, yt = tabs[item["net"]]
        poly = Polygon(item["pts"]).buffer(0)
        fill_rect = box(x_left + 21.0, yb, x_left + 105.0, yt)
        filled = unary_union([poly, fill_rect])
        if filled.geom_type == "Polygon" and (filled.area - poly.area) > 5.0:
            filled_count += 1
            del_poly_items.append({
                "object_type": "polygon",
                "scope": "active_doc",
                "filter": f"Layer={item['layer']}|Net={item['net']}",
            })
            place_tasks.append({
                "points": _clean_shapely_ring(filled),
                "net": item["net"],
                "layer": item["layer"],
                "name": item["name"],
                "pour_over": True,
                "remove_dead": False,
                "pour": False,
            })

    if del_poly_items:
        _run_delete_batch(br, del_poly_items)
        br.tool_items("pcb_place_polygon", place_tasks, chunk_size=20)
        po_items = [
            {
                "object_type": "polygon",
                "scope": "active_doc",
                "filter": f"Layer={task['layer']}|Net={task['net']}",
                "set": "PourOver=2",
            }
            for task in place_tasks
        ]
        br.tool("obj_modify", {"items": po_items})

    repoured = 0
    if repour and (filled_count > 0 or vias_deleted > 0):
        pg = br.tool("pcb_get_polygons", {}) or {}
        indices = [
            int(p["index"])
            for p in (pg.get("polygons") or [])
            if str(p.get("layer") or "") in set(target_layers)
            and str(p.get("net") or "").lower() in (resolved_top.lower(), resolved_bot.lower())
            and p.get("index") is not None
        ]
        if indices:
            br.tool("pcb_repour_polygons", {"indices": indices, "clean_first": True, "timeout": 300})
            repoured = len(indices)

    try:
        br.tool("obj_refresh_document", {})
    except Exception:
        pass

    elapsed = round(time.time() - t0, 2)
    return {
        "ok": True,
        "vias_deleted": vias_deleted,
        "polys_filled": filled_count,
        "repoured": repoured,
        "seconds": elapsed,
        "logs": [
            f"✓ 已还原第七步：删除原边并联过孔 {vias_deleted} 个，填平铺铜挖空 {filled_count} 块，重铺 {repoured} 块（耗时 {elapsed} s）"
        ],
    }

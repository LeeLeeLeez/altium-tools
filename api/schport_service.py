"""原理图 port 父子图同步。

扫描工程层次（proj_get_hierarchy），对选中的子图：
- 缺 entry 的补 entry；
- 子图已删除的 port 对应 entry 删除；
- entry 的 IOType 与子图 port 一致；
- 添加前按需要扩大 sheet symbol，再在空位放置，避免与原有 entry 干涉。
"""

from __future__ import annotations

import os
import time

from . import bridge_service

_HIER_CACHE: tuple[float, str, dict] = (0.0, "", {})


def _hierarchy(max_age: float = 0.0):
    global _HIER_CACHE
    br = bridge_service.get_bridge()
    now = time.time()
    if max_age > 0 and _HIER_CACHE[1] and (now - _HIER_CACHE[0]) <= max_age:
        path, h = _HIER_CACHE[1], _HIER_CACHE[2]
        return path, os.path.dirname(path), h
    prj = br.tool("proj_get_path", {}) or {}
    path = str(prj.get("project_path") or "")
    h = br.tool("proj_get_hierarchy", {}) or {}
    if path and isinstance(h, dict):
        _HIER_CACHE = (time.time(), path, h)
    return path, os.path.dirname(path), h


def _query(br, doc_path, obj_type, props):
    return (br.tool("obj_query", {
        "object_type": obj_type, "properties": props,
        "scope": f"doc:{doc_path}", "limit": 500,
    }) or {}).get("objects") or []


def scan() -> dict:
    prj_path, prj_dir, h = _hierarchy(max_age=0.0)
    sheets = []
    for sh in (h.get("sheets") or []):
        fname = str(sh.get("file") or "")
        if not fname:
            continue
        parents = [str(p) for p in (sh.get("parents") or [])]
        sheets.append({
            "file_path": os.path.join(prj_dir, fname),
            "file_name": fname,
            "ports": [{"name": p.get("name"), "io": p.get("io")}
                      for p in (sh.get("ports") or [])],
            "parents": [{"file_path": os.path.join(prj_dir, p), "file_name": p,
                         "sheet_symbol": ""} for p in parents],
            "port_count": len(sh.get("ports") or []),
            "parent_count": len(parents),
        })
    return {
        "ok": True,
        "project_path": prj_path,
        "sheets": sheets,
        "lines": [
            f"工程：{os.path.basename(prj_path) if prj_path else '—'}",
            f"SchDoc：{len(sheets)} 个",
        ],
    }


def _bbox(sym):
    x1 = float(sym["Location.X"])
    x2 = x1 + float(sym["XSize"])
    y1 = float(sym["Location.Y"]) - float(sym["YSize"])
    y2 = float(sym["Location.Y"])
    return x1, y1, x2, y2


def _inside(e, b):
    try:
        x, y = float(e["Location.X"]), float(e["Location.Y"])
    except (KeyError, TypeError, ValueError):
        return False
    return b[0] <= x <= b[2] and b[1] <= y <= b[3]


def sync(child_path: str) -> dict:
    br = bridge_service.get_bridge()
    _prj_path, prj_dir, h = _hierarchy(max_age=15.0)
    child_name = os.path.basename(child_path)

    child_ports = _query(br, child_path, "ePort", "Name,IOType")
    ports = {str(p.get("Name")): str(p.get("IOType")) for p in child_ports}
    if not ports:
        raise ValueError(f"{child_name} 没有 port，无法同步。")

    child_sheet = next((s for s in (h.get("sheets") or [])
                        if str(s.get("file")) == child_name), None)
    if child_sheet is None:
        _prj_path, prj_dir, h = _hierarchy(max_age=0.0)
        child_sheet = next((s for s in (h.get("sheets") or [])
                            if str(s.get("file")) == child_name), None)
    if child_sheet is None:
        raise ValueError(f"层次里找不到 {child_name}")
    parent_names = [str(p) for p in (child_sheet.get("parents") or [])]

    lines = []
    total_add = total_del = 0
    for pname in parent_names:
        parent_path = os.path.join(prj_dir, pname)
        br.tool("app_set_active_document", {"file_path": parent_path})
        br.claim_document(parent_path)

        q_replies = br.tool_items("obj_query", [
            {
                "object_type": "eSheetSymbol",
                "properties": "SheetName,FileName,Location.X,Location.Y,XSize,YSize",
                "scope": "active_doc", "limit": 500,
            },
            {
                "object_type": "eSheetEntry",
                "properties": "Name,IOType,Side,DistanceFromTop,Location.X,Location.Y",
                "scope": "active_doc", "limit": 500,
            },
        ])
        syms = (q_replies[0] if len(q_replies) > 0 else {}).get("objects") or []
        entries = (q_replies[1] if len(q_replies) > 1 else {}).get("objects") or []
        targets = [s for s in syms if str(s.get("FileName")) == child_name]
        if not targets:
            continue

        del_ops = []
        del_logs = []
        resize_ops = []
        place_items = []
        place_meta = []

        for sym in targets:
            sname = str(sym.get("SheetName") or "")
            b = _bbox(sym)
            inside = [e for e in entries if _inside(e, b)]
            names = {str(e.get("Name")) for e in inside}

            for e in inside:
                nm = str(e.get("Name"))
                if nm not in ports:
                    del_ops.append({
                        "object_type": "eSheetEntry", "scope": "active_doc",
                        "filter": f"Name={nm}|Location.X={e['Location.X']}"
                                  f"|Location.Y={e['Location.Y']}",
                    })
                    del_logs.append(f"{sname} 删除 entry {nm}")

            missing = [p for p in ports if p not in names]
            if not missing:
                continue

            left = [float(e.get("DistanceFromTop") or 0) for e in inside
                    if str(e.get("Side")) == "0"]
            start = (max(left) + 100) if left else 100
            needed = start + 100 * len(missing)
            if needed > float(sym["YSize"]):
                resize_ops.append({
                    "object_type": "eSheetSymbol",
                    "filter": f"SheetName={sname}",
                    "set": f"YSize={needed}",
                    "scope": "active_doc",
                })
                lines.append(f"{sname} 扩高 {sym['YSize']} → {needed}")

            for i, p in enumerate(missing):
                place_items.append({
                    "sheet_name": sname,
                    "entry_name": p,
                    "io_type": "bidirectional",
                    "side": "left",
                    "distance_from_top": start + i * 100,
                })
                place_meta.append((sname, p, ports.get(p, "3")))

        if del_ops:
            br.batch_delete(del_ops)
            total_del += len(del_ops)
            lines.extend(del_logs)

        if resize_ops:
            br.batch_modify(resize_ops)

        if place_items:
            placed_replies = br.tool_items("sch_place_sheet_entry", place_items)
            io_ops = []
            for (sname, p, io), r in zip(place_meta, placed_replies):
                if isinstance(r, dict) and r.get("placed"):
                    total_add += 1
                    io_ops.append({
                        "object_type": "eSheetEntry",
                        "filter": f"Name={p}|Location.X={r.get('x')}"
                                  f"|Location.Y={r.get('y')}",
                        "set": f"IOType={io}",
                        "scope": "active_doc",
                    })
                    lines.append(f"{sname} 新增 entry {p}（IOType={io}）")
                else:
                    lines.append(f"{sname} 新增 {p} 失败")
            if io_ops:
                br.batch_modify(io_ops)

    return {
        "ok": True,
        "child": child_name,
        "added": total_add,
        "deleted": total_del,
        "lines": lines + [f"完成：新增 {total_add}，删除 {total_del}"],
    }

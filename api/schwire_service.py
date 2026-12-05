"""原理图 entry 批量连线：按 sheet symbol 的 entry 在外侧补/删 wire + 同名 net label。"""

from __future__ import annotations

import os

from . import bridge_service
from .schport_service import _hierarchy

LEN = 400.0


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


def scan() -> dict:
    """两段式批量扫描：先批量查各图纸的 eSheetSymbol，再只对含子图框的父图批量查 eSheetEntry。"""
    br = bridge_service.get_bridge()
    prj_path, prj_dir, h = _hierarchy(max_age=0.0)
    sheet_infos = []
    for sh in (h.get("sheets") or []):
        fname = str(sh.get("file") or "")
        if not fname:
            continue
        sheet_infos.append((
            fname,
            os.path.join(prj_dir, fname),
            [str(p) for p in (sh.get("parents") or [])],
        ))

    sym_queries = [{
        "object_type": "eSheetSymbol",
        "properties": "SheetName,FileName,Location.X,Location.Y,XSize,YSize",
        "scope": f"doc:{path}",
        "limit": 1000,
    } for _fname, path, _parents in sheet_infos]
    sym_replies = br.tool_items("obj_query", sym_queries) if sym_queries else []

    syms_by_idx: list[list[dict]] = [
        (r.get("objects") or []) if isinstance(r, dict) else []
        for r in sym_replies
    ]

    # 只对真正含有 SheetSymbol 的父图查询 eSheetEntry，省去大量叶子原理图的无效查询
    non_empty_indices = [i for i, syms in enumerate(syms_by_idx) if syms]
    entry_queries = [{
        "object_type": "eSheetEntry",
        "properties": "Name,Side,DistanceFromTop,Location.X,Location.Y",
        "scope": f"doc:{sheet_infos[i][1]}",
        "limit": 1000,
    } for i in non_empty_indices]
    entry_replies = br.tool_items("obj_query", entry_queries) if entry_queries else []
    entries_by_idx: dict[int, list[dict]] = {
        idx: ((r.get("objects") or []) if isinstance(r, dict) else [])
        for idx, r in zip(non_empty_indices, entry_replies)
    }

    out = []
    for idx, (fname, path, parents) in enumerate(sheet_infos):
        syms = syms_by_idx[idx] if idx < len(syms_by_idx) else []
        entries = entries_by_idx.get(idx, [])
        symbols = []
        for sym in syms:
            b = _bbox(sym)
            rows = []
            for e in entries:
                if _inside(e, b):
                    rows.append({
                        "name": e.get("Name"),
                        "side": e.get("Side"),
                        "x": float(e.get("Location.X") or 0),
                        "y": float(e.get("Location.Y") or 0),
                    })
            symbols.append({
                "sheet_name": sym.get("SheetName"),
                "file_name": sym.get("FileName"),
                "x1": b[0], "y1": b[1], "x2": b[2], "y2": b[3],
                "entries": rows,
            })
        out.append({
            "file_path": path,
            "file_name": fname,
            "parents": parents,
            "symbols": symbols,
        })
    return {
        "ok": True,
        "project_path": prj_path,
        "sheets": out,
        "lines": [f"扫描 {len(out)} 个 SchDoc"],
    }


def _endpoint(side, x, y):
    if str(side) == "0":
        return x - LEN, y
    if str(side) == "1":
        return x + LEN, y
    if str(side) == "2":
        return x, y + LEN
    return x, y - LEN


def apply(action: str, items: list[dict]) -> dict:
    """按文档聚合批量查询 + 单次批量布线/贴标/删除。"""
    br = bridge_service.get_bridge()
    added_w = added_l = deleted_w = deleted_l = 0
    lines = []
    by_doc: dict[str, list[dict]] = {}
    for it in items:
        by_doc.setdefault(str(it.get("sheet_path")), []).append(it)

    for doc_path, rows in by_doc.items():
        br.tool("app_set_active_document", {"file_path": doc_path})
        br.claim_document(doc_path)

        q_replies = br.tool_items("obj_query", [
            {
                "object_type": "eSheetSymbol",
                "properties": "SheetName,Location.X,Location.Y,XSize,YSize",
                "scope": "active_doc", "limit": 1000,
            },
            {
                "object_type": "eSheetEntry",
                "properties": "Name,Side,Location.X,Location.Y",
                "scope": "active_doc", "limit": 1000,
            },
            {
                "object_type": "eWire",
                "properties": "Vertices",
                "scope": "active_doc", "limit": 2000,
            },
            {
                "object_type": "eNetLabel",
                "properties": "Text,Location.X,Location.Y",
                "scope": "active_doc", "limit": 2000,
            },
        ])
        syms = (q_replies[0] if len(q_replies) > 0 else {}).get("objects") or []
        entries = (q_replies[1] if len(q_replies) > 1 else {}).get("objects") or []
        wires = (q_replies[2] if len(q_replies) > 2 else {}).get("objects") or []
        labels = (q_replies[3] if len(q_replies) > 3 else {}).get("objects") or []

        wire_verts = {str(w.get("Vertices") or "") for w in wires}
        existing_labels = []
        for lab in labels:
            if not lab.get("Location.X"):
                continue
            try:
                existing_labels.append((
                    str(lab.get("Text") or ""),
                    float(lab["Location.X"]),
                    float(lab["Location.Y"]),
                    lab["Location.X"],
                    lab["Location.Y"],
                ))
            except (TypeError, ValueError):
                continue

        wires_to_add = []
        labels_to_add = []
        del_ops = []
        del_kinds = []

        for it in rows:
            sname = str(it.get("sheet_name"))
            ename = str(it.get("entry"))
            sym = next((s for s in syms if str(s.get("SheetName")) == sname), None)
            if not sym:
                continue
            b = _bbox(sym)
            ent = next((e for e in entries
                        if str(e.get("Name")) == ename and _inside(e, b)), None)
            if not ent:
                continue
            x = float(ent["Location.X"])
            y = float(ent["Location.Y"])
            ex, ey = _endpoint(ent.get("Side"), x, y)
            seg_a = f"{x:g},{y:g};{ex:g},{ey:g}"
            seg_b = f"{ex:g},{ey:g};{x:g},{y:g}"

            lx = x + (ex - x) * 0.7
            ly = y + (ey - y) * 0.7

            if action == "add":
                if seg_a not in wire_verts and seg_b not in wire_verts:
                    wires_to_add.append({"x1": x, "y1": y, "x2": ex, "y2": ey})
                    wire_verts.add(seg_a)
                if not any(t == ename and abs(lxx - lx) < 80 and abs(lyy - ly) < 80
                           for t, lxx, lyy, _rx, _ry in existing_labels):
                    labels_to_add.append({
                        "text": ename, "x": lx, "y": ly, "orientation": 0,
                    })
                    existing_labels.append((ename, lx, ly, lx, ly))
            else:
                del_ops.append({
                    "object_type": "eWire", "scope": "active_doc",
                    "filter": f"Vertices={seg_a}",
                })
                del_kinds.append("wire")
                for t, lxx, lyy, raw_x, raw_y in existing_labels:
                    if t != ename:
                        continue
                    if str(ent.get("Side")) in ("0", "1"):
                        near = abs(lyy - y) < 8 and (min(x, ex) - 60) <= lxx <= (max(x, ex) + 60)
                    else:
                        near = abs(lxx - x) < 8 and (min(y, ey) - 60) <= lyy <= (max(y, ey) + 60)
                    if near:
                        del_ops.append({
                            "object_type": "eNetLabel", "scope": "active_doc",
                            "filter": f"Text={ename}|Location.X={raw_x}"
                                      f"|Location.Y={raw_y}",
                        })
                        del_kinds.append("label")
            lines.append(f"{sname}.{ename} {'添加' if action == 'add' else '删除'}")

        if action == "add":
            if wires_to_add:
                r = br.tool("sch_place_wires", {"wires": wires_to_add}) or {}
                added_w += int(r.get("placed") or 0)
            if labels_to_add:
                l_replies = br.tool_items("sch_place_net_label", labels_to_add)
                added_l += sum(
                    1 for r in l_replies
                    if isinstance(r, dict) and (r.get("success") or r.get("placed"))
                )
        elif del_ops:
            d_replies = br.batch_delete(del_ops)
            for kind, r in zip(del_kinds, d_replies):
                n = int((r or {}).get("deleted") or (r or {}).get("matched") or 0)
                if kind == "wire":
                    deleted_w += n
                else:
                    deleted_l += n

    return {
        "ok": True,
        "added_wires": added_w,
        "added_labels": added_l,
        "deleted_wires": deleted_w,
        "deleted_labels": deleted_l,
        "lines": lines + [
            f"完成：线 +{added_w} / 标签 +{added_l}；线 -{deleted_w} / 标签 -{deleted_l}"
        ],
    }

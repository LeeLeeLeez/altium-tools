"""QC block face swap.

The JSON layout lists 16 QC blocks, each with ten TopLayer and ten
BottomLayer parts.  A face is swapped by pairing its parts to the other
face by local position (translation, never mirroring), then giving each
part the other side's actual origin/layer/rotation.  That keeps the pads
of the incoming part on the pads the outgoing part occupied, including
pin 5-8 of the MOS and SGND/Vout on the 0805 array.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from . import bridge_service

JSON_DIR = Path(r"E:/project/800-6/PCB_prj/A4_prj/json")
SIDES = (("TopLayer", "Top面"), ("BottomLayer", "Bottom面"))


def _load(path: str = "") -> tuple[Path, dict]:
    if path:
        p = Path(path)
    else:
        files = sorted(JSON_DIR.glob("altium-layout-*.json"),
                       key=lambda x: x.stat().st_mtime, reverse=True)
        if not files:
            raise ValueError(f"目录里没有布局 JSON：{JSON_DIR}")
        p = files[0]
    if not p.is_file():
        raise ValueError(f"找不到 JSON：{p}")
    raw = json.loads(p.read_text("utf-8"))
    data = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
    if not isinstance(data, dict) or not isinstance(data.get("qc_blocks"), list):
        raise ValueError("JSON 里没有 qc_blocks")
    return p, data


def list_jsons() -> dict:
    files = []
    if JSON_DIR.is_dir():
        for p in sorted(JSON_DIR.glob("altium-layout-*.json"),
                        key=lambda x: x.stat().st_mtime, reverse=True):
            files.append({
                "name": p.name, "path": str(p),
                "mtime": p.stat().st_mtime,
            })
    return {"ok": True, "dir": str(JSON_DIR), "files": files}


def blocks(path: str = "") -> dict:
    p, data = _load(path)
    comps = {c.get("designator"): c for c in (data.get("components") or [])}
    out = []
    for q in data.get("qc_blocks") or []:
        name = str(q.get("name") or "")
        members = [str(d) for d in (q.get("components") or [])]
        for side, side_label in SIDES:
            picked = [d for d in members
                      if str((comps.get(d) or {}).get("layer")) == side]
            if not picked:
                continue
            out.append({
                "id": f"{name}|{side}",
                "block": name,
                "side": side,
                "label": f"{name} QC块 · {side_label}",
                "side_label": side_label,
                "count": len(picked),
                "components": picked,
            })
    return {
        "ok": True,
        "json_path": str(p),
        "board_path": str(data.get("board_path") or ""),
        "exported_at": str(data.get("exported_at") or ""),
        "blocks": out,
    }


def _pick(data: dict, option_id: str) -> dict:
    for opt in blocks_from_data(data):
        if opt["id"] == option_id:
            return opt
    raise ValueError(f"JSON 里没有这个 QC 面：{option_id}")


def blocks_from_data(data: dict) -> list[dict]:
    comps = {c.get("designator"): c for c in (data.get("components") or [])}
    out = []
    for q in data.get("qc_blocks") or []:
        name = str(q.get("name") or "")
        members = [str(d) for d in (q.get("components") or [])]
        for side, side_label in SIDES:
            picked = [d for d in members
                      if str((comps.get(d) or {}).get("layer")) == side]
            if picked:
                out.append({"id": f"{name}|{side}", "block": name,
                            "side": side, "label": f"{name} QC块 · {side_label}",
                            "components": picked})
    return out


def _actual(br, designators: list[str]) -> dict:
    """单次读取全板器件属性并在本地索引，替代 20 次串行 obj_query。"""
    wanted = set(designators)
    q = br.tool("obj_query", {
        "object_type": "eComponentObject",
        "properties": "Name,X,Y,Layer,Rotation,Pattern",
        "scope": "active_doc",
        "limit": 5000,
    }) or {}
    by_name = {}
    for o in (q.get("objects") or []):
        nm = str(o.get("Name") or "")
        if nm in wanted:
            by_name[nm] = o
    out = {}
    for d in designators:
        o = by_name.get(d)
        if not o:
            raise ValueError(f"PCB 上找不到器件 {d}")
        out[d] = {
            "x": float(o["X"]), "y": float(o["Y"]),
            "layer": str(o["Layer"]), "rotation": float(o.get("Rotation") or 0),
            "pattern": str(o.get("Pattern") or ""),
        }
    return out


def _pads_many(br, designators: list[str]) -> dict[str, list[dict]]:
    """单次批量获取多颗器件焊盘（替代 20 次串行 pcb_get_component_pads）。"""
    replies = br.tool_items(
        "pcb_get_component_pads",
        [{"designator": d} for d in designators],
    )
    out: dict[str, list[dict]] = {}
    for d, r in zip(designators, replies):
        out[d] = [
            {"name": str(p.get("name") or ""),
             "x": float(p.get("x")), "y": float(p.get("y"))}
            for p in ((r or {}).get("pads") or [])
        ]
    return out


def _pair_by_local(a: list[str], b: list[str], pos: dict) -> list[tuple[str, str]]:
    if len(a) != len(b):
        raise ValueError(f"两个面的器件数不同：{len(a)} / {len(b)}")
    ax = sum(pos[d]["x"] for d in a) / len(a)
    ay = sum(pos[d]["y"] for d in a) / len(a)
    bx = sum(pos[d]["x"] for d in b) / len(b)
    by = sum(pos[d]["y"] for d in b) / len(b)
    cand = []
    for da in a:
        for db in b:
            dx = (pos[da]["x"] - ax) - (pos[db]["x"] - bx)
            dy = (pos[da]["y"] - ay) - (pos[db]["y"] - by)
            cand.append((dx * dx + dy * dy, da, db))
    cand.sort()
    used_a, used_b, pairs = set(), set(), []
    for _, da, db in cand:
        if da in used_a or db in used_b:
            continue
        used_a.add(da)
        used_b.add(db)
        pairs.append((da, db))
    if len(pairs) != len(a):
        raise ValueError("无法一一配对两个面的器件")
    return pairs


def swap(json_path: str, source1: str, source2: str) -> dict:
    p, data = _load(json_path)
    if source1 == source2:
        raise ValueError("请选择两个不同的 QC 面")
    opt1 = _pick(data, source1)
    opt2 = _pick(data, source2)
    board_path = str(data.get("board_path") or "")
    if not board_path:
        raise ValueError("JSON 里没有 board_path")

    br = bridge_service.get_bridge()
    focus = br.tool("pcb_focus_board", {"board_path": board_path}) or {}
    if not focus.get("focused"):
        raise ValueError(f"无法聚焦 JSON 对应的 PcbDoc：{board_path}")
    br.claim_document(board_path)

    a = list(opt1["components"])
    b = list(opt2["components"])
    all_desigs = a + b
    pos = _actual(br, all_desigs)
    for d in a:
        if pos[d]["layer"] != opt1["side"]:
            raise ValueError(f"{d} 当前在 {pos[d]['layer']}，与 JSON 的 {opt1['side']} 不一致")
    for d in b:
        if pos[d]["layer"] != opt2["side"]:
            raise ValueError(f"{d} 当前在 {pos[d]['layer']}，与 JSON 的 {opt2['side']} 不一致")

    pairs = _pair_by_local(a, b, pos)
    pads = _pads_many(br, all_desigs)
    lines = []
    for da, db in pairs:
        if Counter(x["name"] for x in pads[da]) != Counter(x["name"] for x in pads[db]):
            raise ValueError(f"{da} 与 {db} 的焊盘名称不一致，拒绝交换")
        if pos[da]["pattern"] and pos[db]["pattern"] and pos[da]["pattern"] != pos[db]["pattern"]:
            raise ValueError(f"{da} 与 {db} 的封装不同，拒绝交换")
        lines.append(f"{da} ↔ {db}")

    old = {d: dict(pos[d]) for d in all_desigs}
    placements = []
    for da, db in pairs:
        placements.append({"designator": da, "x": pos[db]["x"], "y": pos[db]["y"],
                           "rotation": pos[db]["rotation"], "layer": pos[db]["layer"]})
        placements.append({"designator": db, "x": pos[da]["x"], "y": pos[da]["y"],
                           "rotation": pos[da]["rotation"], "layer": pos[da]["layer"]})

    applied = br.tool("pcb_import_placement", {"placements": placements}) or {}
    if applied.get("failed") or applied.get("mismatched"):
        raise ValueError(f"器件落位失败：{json.dumps(applied, ensure_ascii=False)[:400]}")

    def compare(got, want):
        used = set()
        bad = 0
        worst = 0.0
        for wp in want:
            cand = [(i, p) for i, p in enumerate(got)
                    if i not in used and p["name"] == wp["name"]]
            if not cand:
                bad += 1
                continue
            i, p = min(cand, key=lambda t: (t[1]["x"] - wp["x"]) ** 2
                       + (t[1]["y"] - wp["y"]) ** 2)
            used.add(i)
            e = math.hypot(p["x"] - wp["x"], p["y"] - wp["y"])
            worst = max(worst, e)
            if e > 0.5:
                bad += 1
        return bad, worst

    after_pads = _pads_many(br, all_desigs)
    bad = 0
    worst = 0.0
    for da, db in pairs:
        ba, wa = compare(after_pads[da], pads[db])
        bb, wb = compare(after_pads[db], pads[da])
        bad += ba + bb
        worst = max(worst, wa, wb)
    if bad:
        rollback = []
        for d, o in old.items():
            rollback.append({"designator": d, "x": o["x"], "y": o["y"],
                             "rotation": o["rotation"], "layer": o["layer"]})
        br.tool("pcb_import_placement", {"placements": rollback})
        raise ValueError(f"交换后焊盘复核失败（{bad} 个），已回滚")

    return {
        "ok": True,
        "json_path": str(p),
        "board_path": board_path,
        "source1": opt1["label"],
        "source2": opt2["label"],
        "applied": int(applied.get("applied") or 0),
        "max_error_mil": round(worst, 4),
        "pairs": len(pairs),
        "lines": [
            f"JSON：{p.name}",
            f"交换：{opt1['label']} ↔ {opt2['label']}",
            f"器件：{len(pairs)} 对，最大焊盘偏差 {worst:.4f} mil",
            *lines[:20],
        ],
    }

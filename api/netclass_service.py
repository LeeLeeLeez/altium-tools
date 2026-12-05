"""Rebuild the primary/secondary net classes from a clearance snapshot.

PCB-only net classes can disappear when an ECO synchronises the schematic.
This service reads the latest clearance-check JSON, creates or tops up
PRIMARY and SECONDARY on the active board, and restores the 0.6 mm
class-to-class clearance rule.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import bridge_service

JSON_DIR = Path(r"E:/AI_workspace/clearance_check/json")
RULE = "PRIMARY_SECONDARY_0.6mm"
PRIMARY = "PRIMARY"
SECONDARY = "SECONDARY"


def _folder(path_text: str = "") -> Path:
    """The snapshot folder to read: the caller's, else the built-in one."""
    text = str(path_text or "").strip().strip('"')
    if not text:
        return JSON_DIR
    p = Path(text)
    return p.parent if p.is_file() else p


def _read_snapshot(p: Path) -> dict:
    """Parse one snapshot; encrypted or damaged files say why they cannot."""
    raw_bytes = p.read_bytes()
    if raw_bytes[:15] == b"%TSD-Header-###":
        raise ValueError("文件被加密（%TSD-Header），当前进程读不出来")
    last = None
    raw = None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            raw = json.loads(raw_bytes.decode(enc))
            break
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            last = exc
    if raw is None:
        raise ValueError(f"不是可读的 JSON：{last}")
    if not isinstance(raw, dict):
        raise ValueError("顶层不是 JSON 对象")
    if isinstance(raw.get("classifications"), list):
        return raw
    fmt = str(raw.get("format") or "")
    if fmt.startswith("altium-layout"):
        raise ValueError("这是 altium-layout 布局导出，不是 clearance 快照")
    raise ValueError("不是 clearance-check 快照"
                     + (f"（format={fmt}）" if fmt else ""))


def _latest(folder: str = "") -> tuple[Path, dict, list[tuple[str, str]]]:
    """Newest snapshot that parses, plus the ones skipped before it."""
    where = folder if isinstance(folder, Path) else _folder(folder)
    if not where.is_dir():
        raise ValueError(f"文件夹不存在：{where}")
    files = sorted(where.glob("VPDB_A4_*.json"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        files = sorted(where.glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        raise ValueError(f"文件夹里没有 JSON：{where}")
    skipped: list[tuple[str, str]] = []
    for p in files:
        try:
            return p, _read_snapshot(p), skipped
        except ValueError as exc:
            skipped.append((p.name, str(exc)))
    detail = "；".join(f"{n}：{why}" for n, why in skipped[:4])
    raise ValueError(
        f"{where} 里没有 clearance 快照（{len(skipped)} 个 JSON 都不合格）："
        f"{detail}。请选择 clearance_check/json 这类存放快照的目录。")


def _nets(raw: dict) -> tuple[list[str], list[str]]:
    primary, secondary = [], []
    for row in raw.get("classifications") or []:
        net = str(row.get("net") or "").strip()
        cls = str(row.get("net_class") or "")
        if not net:
            continue
        if cls in ("PRIMARY_SWITCHING", "PRIMARY_CONST"):
            primary.append(net)
        elif cls == "SECONDARY":
            secondary.append(net)
    return sorted(set(primary)), sorted(set(secondary))


def info(folder: str = "") -> dict:
    p, raw, skipped = _latest(folder)
    primary, secondary = _nets(raw)
    warning = ""
    if skipped:
        names = "、".join(n for n, _ in skipped[:4])
        more = " 等" if len(skipped) > 4 else ""
        warning = (f"最新的 {len(skipped)} 个快照读不出来（{names}{more}），"
                   f"已回退到 {p.name}")
    return {
        "ok": True,
        "json_path": str(p),
        "json_name": p.name,
        "json_dir": str(p.parent),
        "skipped": [{"name": n, "reason": why} for n, why in skipped],
        "warning": warning,
        "created_at": raw.get("created_at"),
        "primary_count": len(primary),
        "secondary_count": len(secondary),
        "rule": RULE,
        "gap_mm": 0.6,
    }


def rebuild(folder: str = "") -> dict:
    p, raw, _skipped = _latest(folder)
    primary, secondary = _nets(raw)
    if not primary or not secondary:
        raise ValueError("JSON 中原边或副边网络为空")

    br = bridge_service.get_bridge()
    doc = br.ensure_active_claimed()
    path = str(doc.get("file_path") or "")
    if not path:
        raise ValueError("当前没有活动的 PCB 文档")

    cls_replies = br.tool_items("pcb_create_net_class", [
        {"name": PRIMARY, "nets": primary},
        {"name": SECONDARY, "nets": secondary},
    ])
    r1 = cls_replies[0] if len(cls_replies) > 0 else {}
    r2 = cls_replies[1] if len(cls_replies) > 1 else {}

    rules = br.tool("pcb_get_design_rules", {}) or {}
    existing = next((x for x in (rules.get("rules") or [])
                     if str(x.get("name")) == RULE), None)
    if existing:
        br.tool("pcb_set_rule_properties", {
            "name": RULE,
            "scope1": f"InNetClass('{PRIMARY}')",
            "scope2": f"InNetClass('{SECONDARY}')",
            "gap_mm": 0.6,
            "enabled": True,
        })
        rule_action = "updated"
    else:
        br.tool("pcb_create_design_rule", {
            "name": RULE,
            "rule_type": "clearance",
            "value": 23.622047,
            "scope": f"InNetClass('{PRIMARY}')",
            "scope_2": f"InNetClass('{SECONDARY}')",
            "net_scope": "different_nets",
        })
        # create_design_rule historically ignored scope2; set it explicitly.
        br.tool("pcb_set_rule_properties", {
            "name": RULE,
            "scope1": f"InNetClass('{PRIMARY}')",
            "scope2": f"InNetClass('{SECONDARY}')",
            "gap_mm": 0.6,
            "enabled": True,
        })
        rule_action = "created"

    lines = [
        f"JSON：{p.name}",
        f"{PRIMARY}：{r1.get('nets_added', 0)} 个网络"
        + ("（新建类）" if r1.get("class_created") else "（补入已有类）"),
        f"{SECONDARY}：{r2.get('nets_added', 0)} 个网络"
        + ("（新建类）" if r2.get("class_created") else "（补入已有类）"),
        f"规则 {RULE}：{rule_action}，0.6 mm",
        "Net Class 与规则已写入当前 PCB；建议执行一次 DRC 确认。",
    ]
    return {
        "ok": True,
        "json_path": str(p),
        "board_path": path,
        "primary": {"count": len(primary), "reply": r1},
        "secondary": {"count": len(secondary), "reply": r2},
        "rule": {"name": RULE, "action": rule_action,
                 "gap_mm": 0.6},
        "lines": lines,
    }

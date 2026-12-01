# -*- coding: utf-8 -*-
"""方案审批链：提交 → 管理员确认 → 放行写操作。

存储 data/approvals/approvals.jsonl 是 append-only 日志：
- submit 行记录方案（提交人、角色、业务参数、成本、对客报价）；
- decide 行记录结论（通过/驳回、决定人、备注）；
读取时按 id 折叠成一条状态，任何一次决定都可追溯，不会被覆盖。

管理员的写操作（导出报价、知识库写入）必须先有 approved 的审批单；
normal / 匿名沿用现有 confirm 逻辑，不受影响。
"""

from __future__ import annotations

import json
import secrets
import time

from config import PATHS
from logistics_agent.tools.catalog import file_lock

APPROVAL_DIR = PATHS["data"] / "approvals"
APPROVAL_FILE = APPROVAL_DIR / "approvals.jsonl"

KINDS = ("export", "kb", "plan", "other")
KIND_NAMES = {"export": "报价单导出", "kb": "知识库写入", "plan": "方案确认", "other": "其他"}
DECISIONS = ("approved", "rejected")

APPROVAL_DIR.mkdir(parents=True, exist_ok=True)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _stamp(text: str) -> float:
    try:
        return time.mktime(time.strptime(str(text), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return 0.0


def _append(record: dict) -> dict:
    with file_lock(APPROVAL_FILE):
        with open(APPROVAL_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return record


def _fold() -> list[dict]:
    """把 append-only 日志折叠成当前状态列表（按提交时间倒序）。"""
    if not APPROVAL_FILE.exists():
        return []
    entries: dict[str, dict] = {}
    for line in APPROVAL_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        entry_id = str(row.get("id", ""))
        if not entry_id:
            continue
        if row.get("op") == "submit" or entry_id not in entries:
            entries[entry_id] = {
                "id": entry_id,
                "kind": row.get("kind", "other"),
                "kind_name": KIND_NAMES.get(row.get("kind", "other"), "其他"),
                "submitter": row.get("submitter", ""),
                "submitter_role": row.get("submitter_role", "normal"),
                "summary": row.get("summary", ""),
                "payload": row.get("payload", {}) or {},
                "cost": float(row.get("cost", 0) or 0),
                "customer_price": float(row.get("customer_price", 0) or 0),
                "note": row.get("note", ""),
                "created_at": row.get("ts", ""),
                "status": "pending",
                "decider": "",
                "decider_role": "",
                "decided_at": "",
                "decision_note": "",
                "decided_price": None,
            }
            continue
        target = entries[entry_id]
        if row.get("op") == "decide":
            target["status"] = row.get("decision", "pending")
            target["decider"] = row.get("decider", "")
            target["decider_role"] = row.get("decider_role", "")
            target["decided_at"] = row.get("ts", "")
            target["decision_note"] = row.get("note", "")
            if row.get("customer_price") is not None:
                target["decided_price"] = float(row.get("customer_price") or 0)
    rows = list(entries.values())
    rows.sort(key=lambda r: (_stamp(r.get("created_at", "")), r["id"]), reverse=True)
    return rows


def _public(entry: dict) -> dict:
    """裁掉过大的 payload，前端只看关键字段。"""
    row = dict(entry)
    payload = row.get("payload") or {}
    row["payload"] = {k: (str(v)[:120] if not isinstance(v, (int, float, bool)) else v) for k, v in payload.items()}
    return row


def submit(
    kind: str,
    payload: dict,
    submitter: str,
    submitter_role: str = "normal",
    summary: str = "",
    cost: float = 0,
    customer_price: float = 0,
    note: str = "",
) -> dict:
    if kind not in KINDS:
        kind = "other"
    entry_id = "AP-" + time.strftime("%Y%m%d") + "-" + secrets.token_hex(3)
    record = {
        "id": entry_id,
        "op": "submit",
        "kind": kind,
        "submitter": submitter or "anonymous",
        "submitter_role": submitter_role,
        "summary": (summary or "")[:160],
        "payload": payload if isinstance(payload, dict) else {},
        "cost": round(float(cost or 0), 2),
        "customer_price": round(float(customer_price or 0), 2),
        "note": (note or "")[:200],
        "ts": _now(),
    }
    # payload 兜底瘦身，避免单条审批把 JSONL 撑爆
    if len(json.dumps(record["payload"], ensure_ascii=False)) > 3000:
        record["payload"] = {"truncated": True, "keys": list(payload.keys())[:20]}
    _append(record)
    return get(entry_id) or _public(record)


def get(entry_id: str) -> dict | None:
    entry_id = (entry_id or "").strip()
    if not entry_id:
        return None
    for entry in _fold():
        if entry["id"] == entry_id:
            return _public(entry)
    return None


def list_entries(
    status: str | None = None,
    submitter: str | None = None,
    kind: str | None = None,
    limit: int = 100,
    days: int | None = None,
) -> list[dict]:
    rows = _fold()
    if status:
        rows = [r for r in rows if r["status"] == status]
    if submitter:
        rows = [r for r in rows if r["submitter"].lower() == submitter.lower()]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    if days:
        cutoff = time.time() - max(1, int(days)) * 86400
        rows = [r for r in rows if _stamp(r.get("created_at", "")) >= cutoff]
    rows = rows[: max(1, min(int(limit or 100), 500))]
    return [_public(r) for r in rows]


def decide(
    entry_id: str,
    action: str,
    decider: str,
    decider_role: str = "admin",
    note: str = "",
    customer_price: float | None = None,
) -> tuple[dict | None, str]:
    if action not in DECISIONS:
        return None, "结论只能是 approved 或 rejected"
    entry = get(entry_id)
    if not entry:
        return None, f"审批单不存在：{entry_id}"
    if entry["status"] != "pending":
        return None, f"审批单已是 {entry['status']}，不能重复决定"

    record = {
        "id": entry_id,
        "op": "decide",
        "decision": action,
        "decider": decider or "anonymous",
        "decider_role": decider_role,
        "note": (note or "")[:200],
        "customer_price": None if customer_price is None else round(float(customer_price), 2),
        "ts": _now(),
    }
    _append(record)
    return get(entry_id), ""


def approved_entry(entry_id: str, kind: str | None = None) -> dict | None:
    """写操作放行判断：必须存在且已通过（可选校验类型）。"""
    entry = get(entry_id)
    if not entry or entry["status"] != "approved":
        return None
    if kind and entry["kind"] != kind:
        return None
    return entry


def stats(submitter: str | None = None, days: int | None = None) -> dict:
    rows = list_entries(submitter=submitter, days=days, limit=500)
    submitted = len(rows)
    decided = [r for r in rows if r["status"] in DECISIONS]
    approved = [r for r in decided if r["status"] == "approved"]
    rejected = [r for r in decided if r["status"] == "rejected"]
    pending = [r for r in rows if r["status"] == "pending"]

    hours = []
    for row in decided:
        delta = _stamp(row.get("decided_at", "")) - _stamp(row.get("created_at", ""))
        if delta > 0:
            hours.append(delta / 3600.0)

    return {
        "submitted": submitted,
        "decided": len(decided),
        "approved": len(approved),
        "rejected": len(rejected),
        "pending": len(pending),
        "approval_rate": round(len(approved) / len(decided), 4) if decided else None,
        "reject_rate": round(len(rejected) / len(decided), 4) if decided else None,
        "avg_turnaround_hours": round(sum(hours) / len(hours), 2) if hours else None,
    }


def pnl(submitter: str | None = None, days: int | None = None) -> dict:
    """按审批单统计盈亏：对客运费 − 承运商运费 = 毛利（税费与代理费属代收代付，不计）。"""
    rows = [
        r
        for r in list_entries(submitter=submitter, kind="export", days=days, limit=500)
        if r["status"] == "approved"
    ]
    orders, revenue, cost = [], 0.0, 0.0
    for row in rows:
        pay_cost = float(row.get("cost") or 0)
        price = row.get("decided_price")
        pay_price = float(price) if price not in (None, 0) else float(row.get("customer_price") or 0)
        if pay_price <= 0:
            pay_price = pay_cost  # 未调整对客价 = 平价出单，毛利 0
        revenue += pay_price
        cost += pay_cost
        orders.append(
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "decided_at": row["decided_at"],
                "country": (row.get("payload") or {}).get("country", ""),
                "carrier": (row.get("payload") or {}).get("carrier", ""),
                "cost": round(pay_cost, 2),
                "revenue": round(pay_price, 2),
                "gross": round(pay_price - pay_cost, 2),
                "decider": row.get("decider", ""),
            }
        )
    gross = revenue - cost
    return {
        "orders": len(orders),
        "revenue": round(revenue, 2),
        "cost": round(cost, 2),
        "gross": round(gross, 2),
        "margin_pct": round(gross / revenue, 4) if revenue else None,
        "rows": orders[:50],
        "note": "口径：对客运费收入 − 承运商运费成本；税费、代理清关费按代收代付不计毛利",
    }


__all__ = [
    "KINDS",
    "KIND_NAMES",
    "approved_entry",
    "decide",
    "get",
    "list_entries",
    "pnl",
    "stats",
    "submit",
]

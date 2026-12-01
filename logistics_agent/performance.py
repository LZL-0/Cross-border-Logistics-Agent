# -*- coding: utf-8 -*-
"""绩效考核：按账户统计失误率与盈亏，全部来自真实落盘数据，可逐条溯源。

数据来源（不手工填数、不估算）：
1. 失误率：data/telemetry/live.jsonl 里的工具事件。账户名下的会话由
   data/accounts/session_owner.jsonl 归属，失败次数 ÷ 工具调用次数 即失误率；
   被角色/约束/预算拦截的单列出来，便于区分「调错工具」和「越权被拒」。
2. 盈亏：data/approvals/approvals.jsonl 里该账户提交且已通过审批的报价单，
   对客运费收入 − 承运商运费成本 = 毛利；税费与代理费属代收代付，不计毛利。
3. 活动量：会话数、问答次数、落盘报价单数与金额（data/quotes/quote_log.csv 的 owner 列）。

口径固定、无样本时返回 null 并说明原因，不做任何推测性补数。
"""

from __future__ import annotations

import json
import time

from config import PATHS, PERFORMANCE_WINDOW_DAYS
from logistics_agent import approvals
from logistics_agent.accounts import store
from logistics_agent.tools.catalog import quote_rows

TELEMETRY_FILE = PATHS["telemetry_file"]


def _stamp(text: str) -> float:
    try:
        return time.mktime(time.strptime(str(text), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return 0.0


def _events(cutoff: float) -> list[dict]:
    if not TELEMETRY_FILE.exists():
        return []
    rows: list[dict] = []
    for line in TELEMETRY_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if _stamp(row.get("ts", "")) >= cutoff:
            rows.append(row)
    return rows


def compute(username: str, days: int | None = None) -> dict:
    account = store.get_account(username)
    if not account:
        return {"ok": False, "error": f"账户不存在：{username}"}

    window = max(1, int(days or PERFORMANCE_WINDOW_DAYS))
    cutoff = time.time() - window * 86400
    owners = store.session_owners(window)
    sessions = {sid for sid, owner in owners.items() if owner.lower() == account["username"].lower()}

    tool_calls = 0
    failed = 0
    denied = 0
    by_stage: dict[str, int] = {}
    samples: list[dict] = []
    requests = 0
    for row in _events(cutoff):
        session = str(row.get("session", ""))
        if session not in sessions:
            continue
        kind = row.get("kind", "")
        if kind == "request":
            requests += 1
        if kind != "tool":
            continue
        tool_calls += 1
        ok = bool(row.get("ok", True))
        if ok:
            continue
        failed += 1
        stage = str(row.get("stage", "execute"))
        by_stage[stage] = by_stage.get(stage, 0) + 1
        if stage in ("role", "constraint", "budget"):
            denied += 1
        if len(samples) < 10:
            samples.append(
                {
                    "ts": row.get("ts", ""),
                    "tool": row.get("name", ""),
                    "stage": stage,
                    "reason": str(row.get("result", ""))[:160],
                }
            )

    rate = round(failed / tool_calls, 4) if tool_calls else None
    deny_rate = round(denied / tool_calls, 4) if tool_calls else None

    quote_rows_all = quote_rows()
    mine = [r for r in quote_rows_all if str(r.get("owner", "")).lower() == account["username"].lower()]
    amount_sum = 0.0
    for row in mine:
        try:
            amount_sum += float(row.get("landed_total") or 0)
        except (TypeError, ValueError):
            continue

    approval_stats = approvals.stats(submitter=account["username"], days=window)
    pnl = approvals.pnl(submitter=account["username"], days=window)

    notes = []
    if not tool_calls:
        notes.append("统计窗口内没有该账户名下的工具调用，失误率无样本")
    if not pnl["orders"]:
        notes.append("统计窗口内没有审批通过的报价单，盈亏无样本（盈亏来自审批单的对客价与成本）")
    notes.append("模型失败（llm_error）未写入会话字段，无法归属到个人，故不计入失误率")
    notes.append("失误率 = 失败工具调用 ÷ 工具调用总数；被角色/约束/预算拦截单列为 denied")

    return {
        "ok": True,
        "account": store.public_account(account),
        "window": {"days": window, "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cutoff))},
        "mistake": {
            "rate": rate,
            "deny_rate": deny_rate,
            "tool_calls": tool_calls,
            "failed": failed,
            "denied": denied,
            "by_stage": by_stage,
            "samples": samples,
            "approval_reject_rate": approval_stats["reject_rate"],
            "approvals_decided": approval_stats["decided"],
        },
        "pnl": pnl,
        "activity": {
            "sessions": len(sessions),
            "requests": requests,
            "quotes": len(mine),
            "amount_sum": round(amount_sum, 2),
        },
        "approvals": approval_stats,
        "notes": notes,
    }


def overview(days: int | None = None) -> dict:
    """super_admin 视角：所有 admin 的汇总对比（按失误率升序）。"""
    admins = store.list_accounts(role="admin", status="active")
    rows = []
    for item in admins:
        detail = compute(item["username"], days)
        rows.append(
            {
                "username": item["username"],
                "display": item.get("display", ""),
                "status": item.get("status", ""),
                "mistake_rate": detail.get("mistake", {}).get("rate"),
                "tool_calls": detail.get("mistake", {}).get("tool_calls", 0),
                "orders": detail.get("pnl", {}).get("orders", 0),
                "gross": detail.get("pnl", {}).get("gross", 0),
                "margin_pct": detail.get("pnl", {}).get("margin_pct"),
                "quotes": detail.get("activity", {}).get("quotes", 0),
            }
        )
    rows.sort(key=lambda r: (r["mistake_rate"] if r["mistake_rate"] is not None else 2.0, -r["gross"]))
    return {"ok": True, "days": max(1, int(days or PERFORMANCE_WINDOW_DAYS)), "admins": rows}


__all__ = ["compute", "overview"]

# -*- coding: utf-8 -*-
"""FastAPI 入口：/api/ask 等路由 + 托管 ui/ 静态资源。

启动：
    uvicorn server:app --host 127.0.0.1 --port 8000
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import (
    ACCOUNT_TOKEN_TTL,
    AGENT_PERMISSION_MODE,
    APPROVAL_REQUIRED_FOR_ADMIN,
    CORS_ALLOW_LOOPBACK,
    CORS_ORIGINS,
    HOST,
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MAX_TOKENS,
    LLM_MODEL,
    LLM_TEMPERATURE,
    MAX_TOOL_CALLS,
    PATHS,
    PORT,
    REALTIME_ENABLED,
    REALTIME_TIMEOUT,
    ROOT,
    SEARCH_BASE_URL,
    SERVE_FRONTEND,
    FX_BASE_URL,
    TOOL_NET_ALLOWLIST,
    TOOL_NET_POLICY,
)
from logistics_agent import approvals, performance
from logistics_agent.accounts import store as accounts
from logistics_agent.Agents import Supervisor
from logistics_agent.core.constraint.layer import check_tool_call
from logistics_agent.core.dispatch.orchestrator import Orchestrator
from logistics_agent.core.perception.session import ensure_session
from logistics_agent.core.telemetry import live
from logistics_agent.tools.catalog import quote_rows
from logistics_agent.tools.clearance import estimate_clearance, port_status
from logistics_agent.tools.knowledge import lookup_country, match_hs_candidates
from logistics_agent.tools.rates import compare_rates, list_carriers
from logistics_agent.tools.realtime import fetch_page, fx_rate, scfi_index, search_web
from logistics_agent.tools.shipment import export_quote, plan_shipment

VERSION = "20261201"

app = FastAPI(
    title="跨境物流引擎",
    description="海关数据 + 承运商资源：清关时效预估与多承运商比价",
    version=VERSION,
)

_LOOPBACK_ORIGIN = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$")
_ALLOWED_ORIGINS = set(CORS_ORIGINS)

app.add_middleware(
    CORSMiddleware,
    # 前后端同域时用不到；分离部署时把前端域名填进 CORS_ORIGINS。
    # 环回地址任意端口默认放行，方便本机「静态站 5173 + API 8000」调试。
    allow_origins=list(CORS_ORIGINS),
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$" if CORS_ALLOW_LOOPBACK else None,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Auth-Token"],
    max_age=600,
)


def _origin_allowed(origin: str, host: str) -> bool:
    """写操作来源判定：同源 / 白名单 / 环回，三者之一才放行。"""
    origin = (origin or "").strip().rstrip("/")
    if not origin:
        return True  # 非浏览器客户端（curl / 服务端调用）不带 Origin
    netloc = urlparse(origin).netloc.lower()
    if netloc and netloc == (host or "").lower():
        return True
    if origin in _ALLOWED_ORIGINS:
        return True
    return bool(CORS_ALLOW_LOOPBACK and _LOOPBACK_ORIGIN.match(origin))


@app.middleware("http")
async def _origin_guard(request, call_next):
    """写操作只接受同源/白名单来源，挡住任意网页对 API 的跨源写入。

    前后端分离后前端可能是另一个域名，因此判断依据从「必须同源」改为来源白名单；
    没有 Origin 头的请求（curl、服务端脚本）不受影响。
    """
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        if origin and not _origin_allowed(origin, request.headers.get("host") or ""):
            live.log("blocked_cross_origin", path=request.url.path, origin=origin[:80])
            return JSONResponse(
                status_code=403,
                content={"ok": False, "error": "跨源写操作被拒绝：来源不在 CORS_ORIGINS 白名单"},
            )
    return await call_next(request)

# 前端静态资源统一挂在根路径（见文件末尾），不再单独挂 /ui

# 调试平面：仅 DEBUG_TOOLKIT=1 时挂载，正式包不加载
from debug_kit.flags import DEBUG as _DEBUG  # noqa: E402

if _DEBUG:
    from debug_kit.router import router as _debug_router

    import debug_kit.tool  # noqa: F401  导入即注册 debugger 角色工具

    app.include_router(_debug_router)

    _DEBUG_HTML = Path(__file__).parent / "debug_kit" / "ui" / "debug.html"

    def _debug_page():
        """禁止缓存，避免浏览器一直拿着旧版调试页。"""
        return FileResponse(
            _DEBUG_HTML,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    app.get("/debug", include_in_schema=False)(lambda: _debug_page())
    app.get("/debug/debug.html", include_in_schema=False)(lambda: _debug_page())

    app.mount(
        "/debug",
        StaticFiles(directory=str(Path(__file__).parent / "debug_kit" / "ui")),
        name="debug",
    )

SUPERVISOR = Supervisor()
ORCHESTRATOR = Orchestrator(SUPERVISOR)


# ------------------------- 三级账户：鉴权 -------------------------


def _principal(request: Request) -> dict | None:
    """从 X-Auth-Token 解析当前账户；匿名返回 None（视同 normal）。"""
    return accounts.resolve_token(request.headers.get("x-auth-token", ""))


def _role(account: dict | None) -> str:
    return (account or {}).get("role", "normal")


def _gate_write(account: dict | None, approval_id: str, kind: str) -> tuple[bool, str, str]:
    """写操作闸门。

    - normal / 匿名：沿用现有 confirm 逻辑，直接放行，行为不变；
    - admin / super_admin：必须先有同类型、已通过的审批单；
    - 放行时返回归属账户名（写进 quote_log.owner，供绩效考核）。
    """
    if not account or account.get("role") == "normal":
        return True, "normal：沿用现有 confirm 逻辑", (account or {}).get("username", "")
    if not APPROVAL_REQUIRED_FOR_ADMIN:
        return True, "已关闭管理员强制审批（APPROVAL_REQUIRED_FOR_ADMIN=0）", account["username"]
    entry = approvals.approved_entry(approval_id, kind=kind)
    if not entry:
        return (
            False,
            f"管理员写操作需先提交审批单并通过：POST /api/approvals → POST /api/approvals/{'{id}'}/decide（kind={kind}）",
            "",
        )
    # 谁的单谁背指标：用别人提交且已通过的单出单时，归属仍记提交人
    owner = entry.get("submitter") or account["username"]
    if owner == "anonymous":
        owner = account["username"]
    return True, f"审批单 {entry['id']} 已通过", owner


class LoginIn(BaseModel):
    username: str = Field(..., min_length=1, max_length=32)
    password: str = Field(..., min_length=1, max_length=128)


@app.post("/api/auth/login")
def api_login(payload: LoginIn) -> dict:
    account, error = accounts.authenticate(payload.username, payload.password)
    if not account:
        live.log("login_failed", username=payload.username[:32], error=error)
        return {"ok": False, "error": error}
    token = accounts.issue_token(account)
    live.log("login", username=account["username"], role=account["role"])
    return {
        "ok": True,
        "token": token,
        "expires_in": ACCOUNT_TOKEN_TTL,
        "account": accounts.public_account(account),
    }


@app.post("/api/auth/logout")
def api_logout(request: Request) -> dict:
    token = request.headers.get("x-auth-token", "")
    return {"ok": accounts.revoke_token(token)}


@app.get("/api/auth/me")
def api_me(request: Request) -> dict:
    account = _principal(request)
    return {
        "ok": True,
        "anonymous": account is None,
        "role": _role(account),
        "account": accounts.public_account(account),
    }


@app.get("/api/accounts")
def api_accounts(request: Request, role: str = "", status: str = "") -> dict:
    account = _principal(request)
    if _role(account) != "super_admin":
        return {"ok": False, "error": "仅超级管理员可查看账户列表"}
    return {
        "ok": True,
        "data": {
            "summary": accounts.summary(),
            "accounts": accounts.list_accounts(role=role or None, status=status or None),
        },
    }


class AccountIn(BaseModel):
    username: str = Field(..., min_length=3, max_length=24)
    password: str = Field(..., min_length=8, max_length=128)
    role: str = Field("admin", max_length=12)
    display: str = Field("", max_length=24)
    note: str = Field("", max_length=120)


@app.post("/api/accounts")
def api_account_create(payload: AccountIn, request: Request) -> dict:
    account = _principal(request)
    if _role(account) != "super_admin":
        return {"ok": False, "error": "仅超级管理员可创建子账户"}
    created, error = accounts.create_account(
        username=payload.username,
        password=payload.password,
        role=payload.role,
        display=payload.display,
        created_by=account["username"],
        note=payload.note,
    )
    if not created:
        return {"ok": False, "error": error}
    live.log("account_create", username=created["username"], role=created["role"], by=account["username"])
    return {"ok": True, "data": created}


@app.post("/api/accounts/{username}/status")
def api_account_status(username: str, request: Request, status: str = "active") -> dict:
    account = _principal(request)
    if _role(account) != "super_admin":
        return {"ok": False, "error": "仅超级管理员可停用/启用账户"}
    result, error = accounts.set_status(username, status, operator=account["username"])
    if not result:
        return {"ok": False, "error": error}
    live.log("account_status", username=username, status=status, by=account["username"])
    return {"ok": True, "data": result}


@app.post("/api/accounts/{username}/password")
def api_account_password(username: str, request: Request, password: str = "") -> dict:
    account = _principal(request)
    if _role(account) != "super_admin":
        return {"ok": False, "error": "仅超级管理员可重置口令"}
    result, error = accounts.reset_password(username, password, operator=account["username"])
    if not result:
        return {"ok": False, "error": error}
    live.log("account_password", username=username, by=account["username"])
    return {"ok": True, "data": result}


# ------------------------- 审批链 -------------------------


class ApprovalIn(BaseModel):
    kind: str = Field("export", max_length=12)
    payload: dict = {}
    summary: str = Field("", max_length=160)
    cost: float = Field(0, ge=0, le=1_000_000_000)
    customer_price: float = Field(0, ge=0, le=1_000_000_000)
    note: str = Field("", max_length=200)


class DecideIn(BaseModel):
    action: str = Field(..., max_length=12)
    note: str = Field("", max_length=200)
    customer_price: float | None = None


@app.post("/api/approvals")
def api_approval_submit(payload: ApprovalIn, request: Request) -> dict:
    account = _principal(request)
    entry = approvals.submit(
        kind=payload.kind,
        payload=payload.payload,
        submitter=(account or {}).get("username", "anonymous"),
        submitter_role=_role(account),
        summary=payload.summary,
        cost=payload.cost,
        customer_price=payload.customer_price,
        note=payload.note,
    )
    live.log("approval_submit", id=entry["id"], approval_kind=entry["kind"], submitter=entry["submitter"])
    return {"ok": True, "data": entry}


@app.get("/api/approvals")
def api_approvals(request: Request, status: str = "", kind: str = "", limit: int = 100) -> dict:
    account = _principal(request)
    role = _role(account)
    submitter = None
    if role not in ("admin", "super_admin"):
        # 普通用户/匿名只能看自己提交的单子
        submitter = (account or {}).get("username", "anonymous")
    rows = approvals.list_entries(status=status or None, kind=kind or None, submitter=submitter, limit=limit)
    return {
        "ok": True,
        "data": {
            "role": role,
            "pending": approvals.stats(submitter=submitter if submitter else None)["pending"],
            "entries": rows,
        },
    }


@app.post("/api/approvals/{entry_id}/decide")
def api_approval_decide(entry_id: str, payload: DecideIn, request: Request) -> dict:
    account = _principal(request)
    if _role(account) not in ("admin", "super_admin"):
        return {"ok": False, "error": "仅管理员或超级管理员可确认方案"}
    entry, error = approvals.decide(
        entry_id=entry_id,
        action=payload.action,
        decider=account["username"],
        decider_role=account["role"],
        note=payload.note,
        customer_price=payload.customer_price,
    )
    if not entry:
        return {"ok": False, "error": error}
    live.log("approval_decide", id=entry_id, decision=payload.action, by=account["username"])
    return {"ok": True, "data": entry}


# ------------------------- 绩效考核 -------------------------


@app.get("/api/performance")
def api_performance(request: Request, account: str = "", days: int = 0) -> dict:
    me = _principal(request)
    if _role(me) != "super_admin":
        return {"ok": False, "error": "仅超级管理员可查看绩效考核"}
    if account:
        return performance.compute(account, days or None)
    return performance.overview(days or None)


class AskIn(BaseModel):
    text: str = Field("", max_length=5000)
    session_id: str | None = None


class QuoteIn(BaseModel):
    country: str = Field(..., min_length=1, max_length=40)
    weight_kg: float = Field(1, gt=0, le=1_000_000)
    length: float = Field(0, ge=0, le=10_000)
    width: float = Field(0, ge=0, le=10_000)
    height: float = Field(0, ge=0, le=10_000)
    mode: str = Field("", max_length=20)
    pieces: int = Field(1, ge=1, le=100_000)
    hs: str = Field("", max_length=20)
    declared_value: float = Field(0, ge=0, le=1_000_000_000)
    docs_provided: list[str] | None = None
    prefer: str = Field("balance", max_length=20)


class ClearanceIn(BaseModel):
    country: str = Field(..., min_length=1, max_length=40)
    mode: str = Field("express", max_length=20)
    hs: str = Field("", max_length=20)
    docs_provided: list[str] | None = None
    port: str = Field("", max_length=40)
    declared_value: float = Field(0, ge=0, le=1_000_000_000)


class PlanIn(QuoteIn):
    pass


class ExportIn(BaseModel):
    country: str = Field(..., min_length=1, max_length=40)
    carrier: str = Field(..., min_length=1, max_length=100)
    mode: str = Field("", max_length=20)
    weight_kg: float = Field(0, ge=0, le=1_000_000)
    declared_value: float = Field(0, ge=0, le=1_000_000_000)
    freight_total: float = Field(0, ge=0, le=1_000_000_000)
    tax: float = Field(0, ge=0, le=1_000_000_000)
    landed_total: float = Field(0, ge=0, le=1_000_000_000)
    eta_date: str = Field("", max_length=40)
    note: str = Field("", max_length=200)
    approval_id: str = Field("", max_length=40)


def _guard(fn, *args, **kwargs):
    """统一兜底：工具异常转成结构化错误，不让 500 直接打到前端。"""
    try:
        return {"ok": True, "data": fn(*args, **kwargs)}
    except Exception as exc:  # noqa: BLE001
        live.log("api_error", fn=getattr(fn, "__name__", str(fn)), error=str(exc)[:300])
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@app.post("/api/ask")
def ask(payload: AskIn, request: Request) -> dict:
    """一次问答：Supervisor 规则路由 → 业务智能体 → 统一结构。"""
    if not (payload.text or "").strip():
        return {"answer": "请输入内容。", "trace": [], "agent": "supervisor"}
    account = _principal(request)
    sid = ensure_session(payload.session_id)
    result = ORCHESTRATOR.handle(payload.text, sid)
    if account:  # 登录用户的会话归属到账户，绩效考核按会话回溯
        accounts.record_session(sid, account)
    if _DEBUG:  # 调试平面内存记录，未开启时零开销
        from debug_kit import recorder

        recorder.record(
            "ask",
            session_id=payload.session_id or "",
            agent=result.get("agent", ""),
            text=payload.text[:60],
        )
    return result


@app.post("/api/quote")
def api_quote(payload: QuoteIn) -> dict:
    """结构化比价（供询价表单直接调用）。"""
    return _guard(compare_rates, **payload.model_dump())


@app.post("/api/plan")
def api_plan(payload: PlanIn) -> dict:
    """结构化全链路方案。"""
    return _guard(plan_shipment, **payload.model_dump())


@app.post("/api/clearance")
def api_clearance(payload: ClearanceIn) -> dict:
    """结构化清关时效预估。"""
    return _guard(estimate_clearance, **payload.model_dump())


@app.post("/api/export")
def api_export(payload: ExportIn, request: Request) -> dict:
    """导出报价单：normal 沿用 confirm 逻辑；admin/super 需已通过的审批单。"""
    account = _principal(request)
    ok, reason, owner = _gate_write(account, payload.approval_id, "export")
    if not ok:
        return {"ok": False, "need_approval": True, "error": reason}
    args = {**payload.model_dump(), "confirm": True, "owner": owner}
    args.pop("approval_id", None)
    ok, reason = check_tool_call("shipment.export_quote", args)
    if not ok:
        return {"ok": False, "error": reason}
    return _guard(export_quote, **args)


@app.get("/api/carriers")
def api_carriers(country: str = "", mode: str = "") -> dict:
    return _guard(list_carriers, country=country, mode=mode)


@app.get("/api/country")
def api_country(country: str) -> dict:
    return _guard(lookup_country, country=country)


@app.get("/api/ports")
def api_ports(port: str = "") -> dict:
    return _guard(port_status, port=port)


@app.get("/api/hs")
def api_hs(keyword: str = "", hs: str = "", limit: int = 5) -> dict:
    candidates = match_hs_candidates(keyword, hs, limit)
    return {"ok": True, "data": {"found": bool(candidates), "candidates": candidates}}


@app.get("/api/duty")
def api_duty(hs: str = "", country: str = "", declared_value: float = 0, freight: float = 0) -> dict:
    """指定 HS + 目的国的税费测算（供合规页使用）。"""
    from logistics_agent.tools.knowledge import duty_calc

    return _guard(duty_calc, hs=hs, country=country, declared_value=declared_value, freight=freight)


@app.get("/api/stats")
def api_stats() -> dict:
    data = SUPERVISOR.stats()
    data["quotes"]["recent"] = quote_rows()[-5:]
    try:
        from logistics_agent.core.kb_ingest import confirmed_items, list_candidates

        data["knowledge"]["hs_auto"] = len(confirmed_items())
        data["knowledge"]["candidates_pending"] = len(list_candidates("pending"))
    except Exception:  # noqa: BLE001 统计失败不影响主接口
        pass
    return data


@app.get("/api/quotes")
def api_quotes(limit: int = 20) -> dict:
    rows = quote_rows()
    return {"ok": True, "data": {"total": len(rows), "rows": rows[-max(1, min(limit, 200)):]}}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)) -> dict:
    """上传 csv/txt/md 到 data/uploads（只保留文件名，防目录穿越）。"""
    name = Path(file.filename or "upload.bin").name
    suffix = Path(name).suffix.lower()
    if suffix not in {".csv", ".txt", ".md"}:
        return {"ok": False, "error": "仅支持 csv / txt / md"}
    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        return {"ok": False, "error": "文件超过 5MB 限制"}
    target = PATHS["uploads"] / name
    target.write_bytes(content)
    live.log("upload", filename=name, size=len(content))
    return {"ok": True, "filename": name, "size": len(content)}


# ------------------------- 实时接入 -------------------------


@app.get("/api/realtime/search")
def api_realtime_search(q: str, top_k: int = 5) -> dict:
    """联网检索（Bing RSS）：调试与前端验证用。"""
    return _guard(search_web, query=q, top_k=top_k)


@app.get("/api/realtime/fx")
def api_realtime_fx(base: str = "USD", symbols: str = "CNY,EUR,JPY,GBP,HKD,AUD") -> dict:
    """实时汇率（日更，带更新时刻）。"""
    return _guard(fx_rate, base=base, symbols=symbols)


@app.get("/api/realtime/fetch")
def api_realtime_fetch(url: str, max_chars: int = 0) -> dict:
    """抓取网页正文（纯文本摘要）。"""
    return _guard(fetch_page, url=url, max_chars=max_chars)


@app.get("/api/realtime/scfi")
def api_realtime_scfi() -> dict:
    """SCFI 上海出口集装箱运价指数（最新一期综合指数）。"""
    return _guard(scfi_index)


@app.get("/api/realtime/market")
def api_realtime_market(force: bool = False) -> dict:
    """看板顶栏行情：SCFI + 主要货币汇率（板块快照共用同一份缓存）。"""
    from logistics_agent.core.live_feed import market

    return _guard(market, force=force)


@app.get("/api/realtime/news")
def api_realtime_news(q: str, limit: int = 3) -> dict:
    """按关键词并发检索资讯，返回去重后的条目（前端「实时参考」区块用）。"""
    from logistics_agent.core.live_feed import news

    return _guard(news, queries=[q], limit=limit)


# ------------------------- 知识库周更 -----------------


@app.post("/api/kb/run")
def api_kb_run() -> dict:
    """立即生成本周候选更新（只写 weekly/ 周报，不改知识库本体）。"""
    from logistics_agent.core.kb_sync import build_proposal

    return _guard(build_proposal, trigger="manual")


@app.get("/api/kb/proposal")
def api_kb_proposal() -> dict:
    """查看最新周报（行情候选 + 口岸时效候选 + 报告路径）。"""
    from logistics_agent.core.kb_sync import latest_proposal

    data = latest_proposal()
    if not data:
        return {"ok": False, "error": "还没有周报，先调用 POST /api/kb/run", "data": None}
    return {"ok": True, "data": data}


@app.get("/api/kb/history")
def api_kb_history(limit: int = 12) -> dict:
    from logistics_agent.core.kb_sync import history

    return {"ok": True, "data": history(limit)}


@app.post("/api/kb/apply")
def api_kb_apply(request: Request, confirm: bool = False, approval_id: str = "") -> dict:
    """确认写入：备份后覆盖 ports.json / market_baseline.json / 品类 auto_items。

    管理员需先有已通过的 kb 类审批单（普通/匿名沿用现有 confirm）。
    """
    from logistics_agent.core.kb_sync import apply_latest

    account = _principal(request)
    ok, reason, _owner = _gate_write(account, approval_id, "kb")
    if not ok:
        return {"ok": False, "need_approval": True, "error": reason}
    result = apply_latest(confirm=confirm)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "写入失败")}
    return {"ok": True, "data": result}


# ------------------------- 品类候选（自动收录） -------------------------


@app.get("/api/kb/candidates")
def api_kb_candidates(status: str = "pending", limit: int = 50) -> dict:
    """待审/已忽略的品类候选；pending 不参与 HS 匹配与税费测算。"""
    from logistics_agent.core.kb_ingest import list_candidates

    return _guard(list_candidates, status=status, limit=limit)


@app.post("/api/kb/candidates/confirm")
def api_kb_confirm(
    request: Request, id: str = "", hs: str = "", name: str = "", note: str = "", approval_id: str = ""
) -> dict:
    """确认候选写入知识库（hs_codes.json 的 auto_items），可选改 HS 或补备注。"""
    from logistics_agent.core.kb_ingest import review

    account = _principal(request)
    ok, reason, _owner = _gate_write(account, approval_id, "kb")
    if not ok:
        return {"ok": False, "need_approval": True, "error": reason}
    selector = id or hs or name
    return _guard(review, selector, action="confirm", note=(note or (f"确认 HS={hs}" if hs else "")).strip())


@app.post("/api/kb/candidates/reject")
def api_kb_reject(id: str = "", hs: str = "", name: str = "", note: str = "") -> dict:
    """忽略候选：留在候选表标 rejected，7 天内不再自动检索该品类。"""
    from logistics_agent.core.kb_ingest import review

    return _guard(review, (id or hs or name), action="reject", note=note)


@app.post("/api/kb/ingest")
def api_kb_ingest(keyword: str = "") -> dict:
    """手动触发一次品类检索收录（用于未收录品类补录）。"""
    from logistics_agent.core.kb_ingest import ingest

    if not (keyword or "").strip():
        return {"ok": False, "error": "keyword 为空"}
    return _guard(ingest, keyword.strip(), trigger="manual")


def _probe(name: str, fn) -> dict:
    started = time.time()
    try:
        payload = fn()
        return {
            "ok": True,
            "latency_ms": int((time.time() - started) * 1000),
            "detail": payload,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "latency_ms": int((time.time() - started) * 1000),
            "error": f"{type(exc).__name__}: {exc}"[:240],
        }


@app.get("/api/realtime/health")
def api_realtime_health(probe_llm: bool = True) -> dict:
    """三段健康检查：模型、检索、汇率。前端「实时接入」卡片直接展示。"""
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

    def llm_check():
        if not LLM_API_KEY:
            raise RuntimeError("未配置 LLM_API_KEY（当前走规则兜底）")
        from openai import OpenAI

        client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL, timeout=min(REALTIME_TIMEOUT, 20))
        resp = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=8,
            temperature=0,
        )
        return {"model": LLM_MODEL, "base_url": LLM_BASE_URL, "reply": (resp.choices[0].message.content or "")[:40]}

    checks = {
        "llm": _probe("llm", llm_check) if probe_llm else {"ok": bool(LLM_API_KEY), "skipped": True},
        "search": _probe("search", lambda: search_web("跨境物流 运价", 2)),
        "fx": _probe("fx", lambda: fx_rate("USD", "CNY")),
        "scfi": _probe("scfi", scfi_index),
    }
    result = {
        "time": now,
        "realtime_enabled": REALTIME_ENABLED,
        "net_policy": TOOL_NET_POLICY,
        "allowlist": list(TOOL_NET_ALLOWLIST),
        "sources": {"search": SEARCH_BASE_URL, "fx": FX_BASE_URL, "llm": LLM_BASE_URL},
        "checks": checks,
    }
    live.log("realtime_health", ok={k: v.get("ok") for k, v in checks.items()})
    return result


# ------------------------- 配置读写 -------------------------

ENV_WRITABLE = (
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_TEMPERATURE",
    "REALTIME_ENABLED",
    "SEARCH_BASE_URL",
    "AGENT_PERMISSION_MODE",
    "TOOL_NET_POLICY",
    "TOOL_NET_ALLOWLIST",
    "MAX_TOOL_CALLS",
)


class ConfigIn(BaseModel):
    values: dict[str, str] = {}


@app.get("/api/config")
def read_config() -> dict:
    """返回可写配置（API Key 只报是否已配置，不回传明文）。"""
    return {
        "env": {
            "LLM_MODEL": LLM_MODEL,
            "LLM_BASE_URL": LLM_BASE_URL,
            "LLM_TEMPERATURE": str(LLM_TEMPERATURE),
            "LLM_MAX_TOKENS": str(LLM_MAX_TOKENS),
            "LLM_API_KEY_SET": bool(LLM_API_KEY),
            "REALTIME_ENABLED": "1" if REALTIME_ENABLED else "0",
            "SEARCH_BASE_URL": SEARCH_BASE_URL,
            "AGENT_PERMISSION_MODE": AGENT_PERMISSION_MODE,
            "TOOL_NET_POLICY": TOOL_NET_POLICY,
            "TOOL_NET_ALLOWLIST": ",".join(TOOL_NET_ALLOWLIST),
            "MAX_TOOL_CALLS": str(MAX_TOOL_CALLS),
        },
        "writable": list(ENV_WRITABLE),
        "need_restart": True,
    }


@app.post("/api/config")
def save_config(payload: ConfigIn, request: Request) -> dict:
    """白名单内的配置写回 .env；不热更新，需重启服务。

    暴露到公网时这是高危写口（可改模型地址与 Key 去向），因此只允许超级管理员。
    """
    account = _principal(request)
    if _role(account) != "super_admin":
        return {"ok": False, "error": "仅超级管理员可改写配置"}
    env_path = ROOT / ".env"
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    updated, added = [], []

    for key, raw in (payload.values or {}).items():
        key = str(key).strip().upper()
        if key not in ENV_WRITABLE:
            continue
        value = str(raw).strip().replace("\n", "").replace("\r", "")
        if key == "LLM_BASE_URL" and value and not value.startswith(("http://", "https://")):
            return {"ok": False, "error": "LLM_BASE_URL 必须以 http:// 或 https:// 开头"}
        index = next(
            (i for i, line in enumerate(lines) if "=" in line and line.split("=", 1)[0].strip() == key),
            None,
        )
        if index is None:
            lines.append(f"{key}={value}")
            added.append(key)
        elif lines[index].split("=", 1)[1].strip() != value:
            lines[index] = f"{key}={value}"
            updated.append(key)

    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    live.log("config_save", updated=updated, added=added)
    return {"ok": True, "updated": updated, "added": added, "need_restart": True}


@app.get("/api/debug/tail")
def debug_tail(n: int = 30) -> dict:
    """读取遥测日志最后 n 条，供调试面板展示。"""
    path = PATHS["telemetry_file"]
    if not path.exists():
        return {"events": []}
    count = max(1, min(int(n), 200))
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
    events = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"events": events}


@app.on_event("startup")
def _warm_live() -> None:
    """启动时预热行情（SCFI + 汇率）、挂知识库周更定时器、初始化超级管理员。"""
    from logistics_agent.core.kb_sync import start_scheduler

    bootstrap = accounts.ensure_bootstrap()
    if bootstrap:
        live.log(
            "bootstrap_account",
            username=bootstrap["username"],
            generated=bootstrap["generated"],
            secret_file=bootstrap["secret_file"],
        )
    start_scheduler()
    if not REALTIME_ENABLED:
        return
    import threading

    from logistics_agent.core.live_feed import market

    threading.Thread(target=lambda: market(force=True), daemon=True).start()


_FRONTEND_DIR = PATHS["frontend"]


def _frontend_page(name: str) -> FileResponse:
    """前端静态页（不再做 {{V}} 模板替换，版本号由 config.js 提供）。"""
    return FileResponse(
        _FRONTEND_DIR / name,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/", include_in_schema=False)
def index():
    if not SERVE_FRONTEND:
        return JSONResponse(
            {
                "ok": True,
                "service": "跨境物流引擎 API",
                "version": VERSION,
                "hint": "前端已分离部署：SERVE_FRONTEND=0，页面由 nginx/CDN 托管",
                "docs": "/docs",
            }
        )
    return _frontend_page("index.html")


@app.get("/console", include_in_schema=False)
@app.get("/console.html", include_in_schema=False)
def console_page():
    """三级账户管理台：登录、子账户、审批、绩效考核。"""
    if not SERVE_FRONTEND:
        return JSONResponse({"ok": False, "error": "本服务未托管前端，请访问前端的 console.html"})
    return _frontend_page("console.html")


# 页面用相对路径引用 ./style.css、./app.js，浏览器会解析成 /style.css、/app.js，
# 所以托管前端时把 frontend/ 整体兜底挂在根路径（最后注册，不遮蔽上面已有的 /api、/debug 等路由）。
# 前端独立托管（nginx/CDN）时不需要这一段，SERVE_FRONTEND=0 即不挂载。
if SERVE_FRONTEND:
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR)), name="frontend")


if __name__ == "__main__":  # 手动运行时使用；正常请用 uvicorn server:app
    import uvicorn

    uvicorn.run("server:app", host=HOST, port=PORT, reload=False)


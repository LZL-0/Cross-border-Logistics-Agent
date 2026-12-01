# CHANGELOG

## 20261201（工程清理：去重、去缓存、收紧仓库）

### 删除
- `ui/` 空目录（前端迁到 `frontend/` 后的残留，已无文件）。
- `screenshots/` 空目录。
- 全项目 `__pycache__/`（含 `logistics_agent` 各子包，共 17 个）与 `dist/` 打包产物。
- `data/telemetry/` 下 11-24 遗留的 `server.err.log` / `server.out.log`（真实运行日志在 `.cache/logs`）。

### 代码去重
- `config.py`：删掉 `PATHS["ui"]`（与 `"frontend"` 指向同一个目录、代码中零引用）和 `PATHS["dist"]`（同样零引用）；
  `_DIR_KEYS` 去掉 `dist`。这两个键每次 import 都会 `mkdir`，所以之前每次启动都会重建一个空 `ui/`、`dist/` 目录。
- `server.py`：删掉 `/ui` 静态挂载（根路径已兜底托管 `frontend/`，同一份文件挂了两个 URL，属重复）。

### 仓库卫生（重要）
- `.gitignore` 新增 `dist/`、`*.tar.gz`、`data/accounts/`、`data/approvals/`、`data/telemetry/market_cache.json`。
- `git rm --cached` 停止跟踪 6 个运行时文件：`accounts.json`（含口令哈希）、`bootstrap_secret.txt`（含超级管理员明文口令）、
  `sessions.json`（含有效 token）、`session_owner.jsonl`、`approvals.jsonl`、`market_cache.json`。
  **文件仍保留在本机，只是不再进版本库**——这类数据一旦提交，口令哈希和会话 token 就随仓库历史永久留存。

### 验证
- 重启后 `/`、`/style.css`、`/app.js`、`/config.js`、`/console.html`、`/console.js`、`/debug`、`/api/stats` 全 200；
  `/ui/app.js` 如预期 404（重复路径已去掉）；报价 8 家承运商、推荐顺丰国际、superadmin 登录正常。

## 20261201（前后端分离：前端静态化，后端可上服务器）

### 变更
- **前端拆到独立目录 `frontend/`**（原 `ui/` 整体迁移）：`index.html / console.html / app.js / console.js /
  config.js / style.css`，全部改为相对路径，不再依赖服务端 `{{V}}` 模板替换，可整目录丢给 nginx / CDN / 对象存储。
- **运行时配置 `frontend/config.js`**：`apiBase`（`""`=同域，跨域填后端地址）、`version`；
  前端所有请求统一走 `apiUrl() = apiBase + path`，切换部署形态只改这一个文件。
- **CORS 可配置**：`CORS_ORIGINS`（逗号分隔白名单）+ `CORS_ALLOW_LOOPBACK`（环回任意端口，方便本机 5173+8000 调试）；
  `_same_origin_guard` 改为 `_origin_guard`：同源 / 白名单 / 环回三者之一放行，无 `Origin` 的服务端调用不受影响。
- **服务形态开关**：`HOST / PORT / SERVE_FRONTEND`。`SERVE_FRONTEND=0` 时 `/` 只返回一段 JSON，
  `/console` 提示前端已分离；`SERVE_FRONTEND=1` 时仍由本服务托管 `frontend/`（本机调试零配置）。
- **`/api/config` 写接口收紧为仅超级管理员**（公网暴露时这是能改 `LLM_BASE_URL` 与 Key 去向的高危口）。
- `server.py` 的 `uvicorn.run` 改用 `HOST/PORT` 配置；版本号 `20261125 → 20261201`。
- **修复：本机托管前端时页面空白**。页面改为相对路径后，`./style.css`、`./app.js` 在根路径下会解析成
  `/style.css`、`/app.js`，而只有 `/ui/*` 挂了静态目录，导致 CSS/JS 全部 404、页面裸 HTML。
  `SERVE_FRONTEND=1` 时现在把 `frontend/` **兜底挂在根路径**（最后注册，不遮蔽 `/api`、`/debug`），
  页面地址仍是 `/`，资源 `./xxx` 正常命中；`SERVE_FRONTEND=0`（nginx 托管）不挂载，行为不受影响。
- `requirements.txt` 补 `httpx` / `beautifulsoup4`（代码在用但清单里缺失，服务器重建虚拟环境会直接启动失败）。

### 新增
- `deploy/nginx.conf`：同域（静态 + `/api` 反代）与跨域（纯 API 反代）两种写法，含 HTTPS 提示。
- `deploy/logistics-engine.service`：systemd 单元，`--workers 1`（会话预算与登录计数在进程内，多 worker 会失效）。
- `deploy/README.md`：上传、装依赖、`.env`、systemd、nginx、证书、上线检查清单。

### 验证
- 环回跨端口写请求 200 且回 `Access-Control-Allow-Origin`；非白名单来源 403；预检 OPTIONS 200 且放行 `X-Auth-Token`。
- `SERVE_FRONTEND=0 + DEBUG_TOOLKIT=0` 起临时实例：`/` 返回 JSON、`/console` 提示分离部署、`/debug` 404、`/api/auth/me` 正常。

## 20261201（三级账户 + 方案审批 + 绩效考核）

### 新增
- **三级账户 `logistics_agent/accounts/store.py`**：`super_admin` / `admin` / `normal`。
  口令 PBKDF2-SHA256（12 万次迭代，随机盐），不存明文；token 默认 12 小时，存 `data/accounts/sessions.json`；
  登录失败 5 次锁 10 分钟；停用账户或改密立即撤销该账户全部 token。
  首次启动自动创建超级管理员（口令取 `.env`，未配则随机生成并写 `data/accounts/bootstrap_secret.txt`）。
- **方案审批链 `logistics_agent/approvals.py`**：`submit → decide` 两步，append-only JSONL，
  每次结论留痕不可覆盖；支持 `kind=export/kb/plan/other`、成本与对客报价。
- **绩效考核 `logistics_agent/performance.py`**：按账户统计失误率（失败工具调用 ÷ 工具调用总数，
  越权/约束/预算拦截单列）、盈亏（对客运费 − 承运商运费，税前口径）、审批驳回率、活动量；
  无样本返回 `null` 并写明原因，不做估算。
- **接口**：`/api/auth/login|logout|me`、`/api/accounts`（创建/停用/改密，仅 super_admin）、
  `/api/approvals`（提交/列表/确认）、`/api/performance`（仅 super_admin）、`/console` 管理台页面。
- **管理台前端** `ui/console.html` + `ui/console.js`：登录、账户管理、审批台、绩效看板；
  主看板顶部加身份角标与入口，请求统一带 `X-Auth-Token`。

### 变更
- **写操作闸门**：`/api/export`、`/api/kb/apply`、`/api/kb/candidates/confirm` 对 admin/super_admin
  强制要求已通过的审批单（`approval_id`），否则返回 `need_approval`；normal/匿名**行为完全不变**，
  仍走原来的 `confirm=true`。开关 `APPROVAL_REQUIRED_FOR_ADMIN=0` 可整体关闭。
- `quote_log.csv` 新增 `owner` 列（老文件自动补列，空值=匿名出单），用于绩效归属。
- `/api/ask` 对登录用户记录会话归属（`data/accounts/session_owner.jsonl`），匿名不记录。
- `config.py` 新增 `SUPER_ADMIN_USER / SUPER_ADMIN_PASSWORD / ACCOUNT_TOKEN_TTL /
  APPROVAL_REQUIRED_FOR_ADMIN / PERFORMANCE_WINDOW_DAYS`，`.env.example` 同步。

### 修复
- `live.log("approval_submit", kind=...)` 与 `log(kind, **data)` 的位置参数冲突导致 500，已改名 `approval_kind`。
- `read_csv` 对老文件缺失列返回 `None`，统一转空串，避免下游 `str(None)` 污染。

### 兼容性
- 未登录访问视同 `normal`，主站功能、导出流程、知识库页面均无变化；
- 绩效只能统计**登录后**产生的会话，匿名问答不归属任何账户。


## 20261125（服务端加固 + 运输方式归一化 + APK 1.1.0）

### 修复
- **运输方式显示名被静默降级**：`normalize_mode` 之前只认代码和「拼柜/整柜」等简称，认不出工具自己返回的
  `mode_name`（「海运拼柜 / 海运整柜 / 国际快递」），一律按 `express` 处理。表现为 `/api/quote` 传
  `mode=海运拼柜` 得到 0 家可选、清关时效按快递算 5.0–6.8 天、`/api/ask` 里模型照抄显示名后连续重试直到轮次耗尽。
  现在先按代码匹配，再反查 `_MODE_CN` 显示名，最后查中文简称；**认不出来直接报错并列出可选值**，不再静默按快递。
  同步修改 `android/app/assets/www/engine.js` 的 `normalizeMode`（离线引擎同一份逻辑）。
- **离线导出 CSV 公式注入**：`toCSV` 对以 `= + - @` 开头的字段加 `'` 前缀，避免 Excel 当公式执行。
- **跨源写操作**：`CORSMiddleware` 从 `allow_origins=["*"]` 收紧为只允许本机回环来源；新增同源中间件，
  非 GET 请求若带 `Origin` 且与 `Host` 不一致直接 403。此前任意网页可 `POST /api/config` 改写 `LLM_BASE_URL`
  把 API Key 引到外部地址。`LLM_BASE_URL` 另外限定必须 `http(s)://`。
- **报价 CSV 表头**：`append_rows/read_csv` 改为按首行内容判断表头，BOM-only / 无表头文件会自动补表头再读写；
  表头判定移入文件锁，避免并发重复写头。写入时统一做公式注入转义（`= + - @` 前置 `'`）。
- **入参边界**：`QuoteIn / PlanIn / ClearanceIn / ExportIn / AskIn` 加 `Field` 约束（重量 > 0、件数 ≥ 1、
  货值/费用 ≥ 0、尺寸 ≤ 10m、文本 ≤ 5000 字），非法入参返回 422，不再把负重量按 0.1kg 报价。
- `/api/hs` 少调用一次 `match_hs_candidates`；服务版本号改为 `20261125`。

### 新增
- **回归脚本** `scripts/regression.py`：13 项用例，覆盖运输方式别名、未知方式报错、README 基线、
  CSV 表头自愈与公式转义、Pydantic 边界、HTTP 422、CORS 预检收紧、跨源写配置拦截、同源放行。
  脚本会在随机端口起临时服务，跑完自动关闭，CSV 用例只在临时目录执行。

### 变更
- Android `versionCode 2 → 3`、`versionName 1.1.0 → 1.2.0`，用原 keystore 重新签名，可直接覆盖安装。
- 离线引擎补入参边界：重量 ≤ 0、件数 < 1、货值为负、尺寸为负/超 10m 时直接报错，不再静默按 0.1kg / 1 件报价；
  `scripts/test_engine.js` 增加 7 组边界用例，与 Python 侧口径一致。
- 知识库重新内联（`gen_data.py`），`data.js` 内容与 `data/knowledge/*.json` 一致。

### 验证
- `node scripts/test_engine.js` / `test_api.js` 全过：德国 20kg T 恤 8 家、税费 1664、顺丰 3479.91；
  拼柜 10562.9、47.5–61 天；入参边界 7/7 拦截。
- `python scripts/regression.py` **13/13 通过**；8000 端口实测原失败问法
  「300kg 家具…德国 要海运拼柜」：`plan_shipment` 首轮成功，6 轮全部 ok，不再返回原始 JSON。
- 跨源 `POST /api/config` 返回 403 且 `.env` 未变；`weight_kg=-20`、`pieces=0` 返回 422。

### 注意
- CORS 不再放行 `file://`（Origin: null）；页面请按 README 用 uvicorn 打开，不要直接双击 `ui/index.html`。

## 20261124（未收录品类自动收录 + 周更品类复核）

### 新增
- **品类候选收录**（`logistics_agent/core/kb_ingest.py`）：`ingest / find_pending / review / list_candidates /
  apply_weekly`。`lookup_hs` 未命中时用 `realtime.web_search` 检索 1–2 组 query，抽取 6–10 位 HS、
  认证词与是否带电，写入 `data/knowledge/hs_candidates.json`（pending），保留标题/链接/发布时间/查询词。
- **确认才生效**：候选不参与 HS 匹配与税费测算；`review(action=confirm)` 后写入 `hs_codes.json`
  的 `auto_items`（同基线结构 + `source/confidence/evidence`），`hs_items()` 合并读取，确认后立即生效。
  确认时可改 HS；无 HS 的候选拒绝确认；同一 HS 已存在则合并关键词、不重复登记。
- **周更扩围**：`kb_sync` 周报新增「自动收录品类复核」——重检已确认条目 HS、刷新证据、连续 3 周无证据停用；
  超期且无证据的 pending 进清理建议；`apply_latest` 一并备份 `hs_codes.json` / `hs_candidates.json` 并落盘。
- **API**：`GET /api/kb/candidates`、`POST /api/kb/candidates/confirm|reject`、`POST /api/kb/ingest`。
- **配置页**：新增「品类候选（自动收录）」卡片，可改 HS 后确认入库或忽略；周更卡片显示品类复核摘要。
- **配置项**：`KB_AUTO_INGEST`（默认 1）、`KB_CANDIDATE_TTL_DAYS`（默认 30）；`.env.example` 已补。

### 行为约束
- 同关键词 10 分钟内不重复检索；被忽略的品类 7 天内不再自动检索；检索结果先按品名/英文词过滤，压掉同日无关新闻。
- 自动收录条目的目的国税率未核实时按默认 5% 计，`duty_calc` 返回 `source=auto`、`confidence`、`evidence` 与提示。
- 周更仍只出周报，人工 `confirm=true` 才写盘；写前备份四份文件。

### 验证
- 实测「LED植物生长灯」：未收录 → 检索出候选（HS 85312000，低置信）→ 确认 → `lookup_hs` 命中 `source=auto`
  → `duty_calc` 2000 元货值 DE 税费 556 元（关税 100 + VAT 456，默认 5%）→ 周报复核 verify=1、apply 成功并可继续匹配。
- 测试在知识库完整备份上执行，结束后已回滚测试数据（未留候选与测试周报）。

## 20261123（接入 DeepSeek + 实时取数）

### 新增
- **模型接入**：`.env` 填 `LLM_API_KEY` 即走 DeepSeek（`openai` 兼容接口），
  新增 `LLM_TEMPERATURE` / `LLM_MAX_TOKENS` 两个可调项；`openai` 已装进 `.venv`。
- **实时取数工具**（`logistics_agent/tools/realtime.py`，4 个）：
  - `realtime.web_search`：联网检索最新公开信息（360 结果页为主，Bing RSS 兜底），
    解析 `data-mdurl` 取真实目标地址，跳过广告位与跳转链；
  - `realtime.fetch_page`：抓网页正文转纯文本（去脚本/样式、压空白、限长）；
  - `realtime.scfi_index`：上海航运交易所 SCFI 综合指数（上期/本期/涨跌/涨跌幅/期次日期）；
  - `realtime.fx_rate`：open.er-api 日更汇率（带更新时刻）。
- **调度与提示词**：四个业务角色均可调用实时工具；系统提示里写明今天日期、
  参数名必须与函数签名一致、涉及时效性数据必须先取数并标注「取数时间 + 来源」。
- **可观测与自检**：新增 `/api/realtime/{search, fetch, fx, scfi, health}`；
  「配置」页新增 **实时接入** 卡片，一键检测模型 / 检索 / 汇率 / SCFI 四段链路。
- **配置项**：`REALTIME_ENABLED`、`SEARCH_BASE_URL`、`SEARCH_FALLBACK_URL`、`SEARCH_ENGINE`、
  `FX_BASE_URL`、`SCFI_URL`、`REALTIME_TIMEOUT`、`REALTIME_CACHE_TTL`、`REALTIME_MAX_RESULTS`、
  `FETCH_MAX_CHARS`；`/api/config` 可写，Key 只报名「是否已配置」不回显。

### 变更
- `REACT_MAX_ROUNDS` 默认 4 → 6；工具清单改为「名称(参数: 类型)」签名形式，
  修掉模型自创参数名导致的连续失败（`lookup_hs(query=...)`、`duty_calc(value=...)`）。
- 网络白名单支持 `*` / `*.x.com` / `.x.com` 通配；`NET_TOOLS` 由空集改为实时工具集合。
- `.env.example` 同步新增全部实时项，默认 `TOOL_NET_ALLOWLIST=*`（收紧方式见 README）。

### 安全
- realtime 模块自带 SSRF 防线：仅 http/https、DNS 解析后拦内网/回环/链路本地/保留地址、
  重定向逐跳复检、响应体 ≤2MB、超时与缓存可配；403/404/证书异常给出可读提示。

### 板块实时化（同日第二轮）
- **新增 `logistics_agent/core/live_feed.py`**：`market()`（SCFI + 汇率并发、磁盘兜底）、
  `news()`（检索 + RSS 双通道、跑题过滤、去重）、`panel()` / `safe_panel()`（按板块出快照）。
- **四个业务工具注入 `live`**：`rates.compare_rates`（比价）、`clearance.estimate_clearance`（清关）、
  `knowledge.duty_calc`（合规/税费）、`shipment.plan_shipment`（方案）；只有 `compare()` 层面注入，
  各承运商单次估算不加，避免网络放大。
- **前端**：`ui/index.html` 顶部全局行情条（SCFI / USD-CNY / 更新时间 / 刷新），
  `ui/app.js` 新增 `renderLive()` 与四处接入、`refreshMarket()` 定时刷新（5 分钟），
  `ui/style.css` 新增 `.live-strip` / `.live-chip` / `.live-block` 样式。
- **接口**：新增 `/api/realtime/market`（`force` 跳过缓存）、`/api/realtime/news`；
  服务启动时后台预热行情，避免首屏等 10s。
- **检索鲁棒性**：360 单引擎 6s 上限、Bing 5s；检索结果先按物流语义过滤（剔除百科/维基/
  站点首页/外交部国家概况），不足 2 条时用 `ennews` RSS 按关键词补位；板块资讯整体 8s 预算。
- **新增配置**：`LIVE_TTL`(300s)、`LIVE_NEWS_LIMIT`(3×2 条)；行情兜底缓存落
  `data/telemetry/market_cache.json`。

### 知识库周更（同日第三轮）
- **新增 `logistics_agent/core/kb_sync.py`**：`build_proposal()` 生成周报（行情基线 + 口岸时效候选），
  `apply_latest(confirm=True)` 备份后落盘，`start_scheduler()` 每周定时生成（只生成不改表）。
- **范围与口径**：
  - 行情基线写 `data/knowledge/market_baseline.json`（SCFI + 主要货币汇率），
    并作为 `live_feed.market()` 的二级兜底（实时源与 market_cache 都失效时仍显示上周值并标 stale）；
  - 口岸只盯当周拥堵最重的前 5 个，标题须命中口岸名、排除多港口横向对比稿、排除发布 >120 天的旧文，
    单次最多 ±0.3 天（0.5–8 区间）；无明确信号不改表。
- **人工确认链路**：`POST /api/kb/run` → `GET /api/kb/proposal` → `POST /api/kb/apply?confirm=true`；
  新增 `GET /api/kb/history`；配置页新增「知识库周更」卡片（生成 / 确认写入）。
- **产物与备份**：`data/knowledge/weekly/<stamp>.json|.md` + `latest.json`；每次写入前备份到
  `data/knowledge/_backup/<时间戳>/`；落盘后自动清知识库 `lru_cache`，无需重启生效。
- **新增配置**：`KB_SYNC_ENABLED`、`KB_SYNC_WEEKDAY`(4=周五)、`KB_SYNC_HOUR`(18)。
- **无服务场景**：`scripts/kb_weekly.py` + `scripts/kb_weekly.bat`（只生成周报，日志落
  `data/knowledge/weekly/_task.log`），可挂 Windows 计划任务每周跑一次。
- **不做**：税率表、HS 归类、承运商条款不自动更新（公开源无可核实结构化数据）。

### 检索重构（同日第四轮）
- **新增资讯引擎**：`SEARCH_NEWS_URL=https://news.so.com/ns`，解析 `li.res-list` 的 `data-url` /
  `h3` / `p.summary` / `span.time`，拿真实地址 + 摘要 + 发布时间；`SEARCH_ENGINE` 默认改为 `news,so,bing`。
- **并发与预算**：多引擎同时跑、整体 8s（news/so 6s、bing 5s）；某家已给足候选即提前返回，不等慢引擎；
  只有异常/超时才进 90s 冷却，返回噪声不冷却（避免一次风控把后续查询全拖死）。
- **打分与去重**：关键词覆盖率 0.55 + 标题命中 0.25 + 权威域名 0.2，叠加新鲜度（30 天内 +0.12、
  120 天内 +0.04、一年内 -0.3、更旧 -0.5）；低于 0.2 丢弃；URL + 标题前 30 字去重；
  `_tokens` 去泛词/纯数字、长句只取最长 4 段，命中按 2–3 个词就封顶，避免长句全灭。
- **过滤收紧**：`live_feed._is_junk` 要求**标题**含行业词（英文另有词表），把「午盘播报」「交易大百科」
  这类借摘要混进来的泛内容挡掉；RSS 补位门槛改为 token ≥4 才需 2 个命中。
- **降级可观测**：`/api/realtime/search` 响应新增 `tokens`、`engine`（实际供数引擎），每条结果带
  `score` / `host` / `published`；失败时错误串写明「已过滤 N 条跑题结果」与各引擎状态。
- **超时收紧**：汇率与行情两路各自 8s 上限，超时用 `market_cache.json` 上次成功值兜底；
  板块快照实测比价 0.8–1.4s、清关 1.2s、合规 0.9–1.8s、方案 0.8s。
- **提示词**：实时提示加「检索词用中文短关键词（3–5 段），不要整句英文或长句，查不到就换短说法再试一次」。

---

## 20261121（首版）

### 新增
- **系统骨架**：FastAPI 接入 + Supervisor 规则路由 + 5 个业务智能体（plan / quote / clearance /
  compliance / summarizer）+ 12 个注册工具 + 四道约束检查 + 会话预算 + 遥测。
- **知识库**：`countries.json`（11 国）、`hs_codes.json`（13 品类）、`carriers.json`（9 承运商）、
  `ports.json`（17 口岸），全部内置 JSON，离线可用。
- **计费与比价**：实重/体积重取大与阶梯进位、W/M 计费、整柜 20GP/40HQ 选型、燃油与旺季附加、
  目的港杂费、关税（含 `de minimis` 豁免）与 VAT（CIF 口径）、min-max 归一评分
  （成本 50 / 时效 30 / 准点 8 / 风险 10）。
- **清关时效**：8 类因素加权（单证缺失、认证缺失、品类风险、危险品、自营清关、口岸拥堵、旺季、
  低货值），输出区间、置信度、逐项分解、缺失单证与风险。
- **端到端方案**：比价 + 税费 + 单证缺口 + 四段式时间线 + 风险 + 优化建议。
- **中文口语解析**：国家/方式/重量/尺寸/件数/货值/HS 别名表与正则抽取。
- **看板（原生前端，无构建）**：对话 / 比价 / 清关 / 合规 / 方案 / 调试 / 配置 七个标签，
  含 trace 折叠表、导出按钮、历史报价与遥测 tail。
- **落盘**：`data/quotes/quote_log.csv`（导出即写）、`data/memory/*.jsonl`、`data/telemetry/live.jsonl`。
- **文档**：`README.md`（能力/接口/口径/示例）、`struct.md`（分层/工具矩阵/数据结构/扩展指引）。

### 修复（相对 Q_Reptile 骨架的结构性问题）
- 工具执行增加**角色越权校验**（`GLOBAL_REGISTRY.allows(role, name)`），不再只靠提示词约束；
  实测 `QuoteAgent` 调 `shipment.plan_shipment` 被拒。
- 网络检查改为**递归扫描所有参数**中的 `http(s)` 值（原骨架只查顶层 `url`），清理
  `if name in NET_TOOLS or True` 的恒真分支。
- `SummarizerAgent` 由不可达变为可达：`ROUTE_RULES` 增加「总结/汇总/复盘/统计/报价记录/历史」分支。
- 模型失败转兜底时**合并 LLM 与 classic 两段 trace**，并记录 `llm_error` 遥测，过程可追溯、不重复副作用。
- 补齐 `requirements.txt` 缺失的 `python-multipart`（否则 `/api/upload` 会导致服务启动失败）。

### 修正（本轮自测中发现的口径问题）
- **时间线**：由"按总时效比例切分"改为按真实天数推进（备货 → 干线 → 清关 → 尾程），
  修掉 LCL 场景"干线仅 3–31 天"与实际 34–45 天船期不符的问题。
- **时效口径统一**：比价与方案都改为 `备货 + 干线 + 清关 + 尾程`，方案时间线末段日期与
  `eta_date` 右端一致（此前尾程多算 3 天备货导致不一致）。
- **比价可比性**：不自营清关的承运商统一计入 `AGENCY_CLEARANCE_FEE`（默认 300 元）并写入
  `flags`，避免"未含清关的低价"被误判为最优；机场到机场/港到港另加"不含尾程派送"提示与风险扣分。
  修复后德国 20kg T 恤场景推荐由"中外运空运"变为"顺丰国际"（3,480 元 vs 3,200 元但慢 3 天）。
- **单证默认口径**：方案/比价/清关统一按"已备商业发票与装箱单"估算，并在 `assumptions` 明示，
  避免同一票货在比价页"单证齐全"、方案页"缺发票"的自相矛盾。
- **展示口径**：比价明细补齐「+ 代理清关 300」分项，避免出现 1,236 + 1,664 = 3,200 的对不上账；
  承运商名称已含方式时不再重复括号（修掉"云途物流（专线）（国际快递）"）；窄窗口下结果表格改为横向滚动，
  表头不再被压成竖排。

### 验证
- `compare_rates('德国',20,50×40×30,'6109100010',5000)`：8 家可选，税费 1,664（关税 600 +
  VAT 1,064），推荐顺丰国际 3,479.91 元 / 9.4–14.2 天。
- `estimate_clearance('德国','air','6109100010',已备发票+装箱单)`：5.6–8.1 工作日，置信度低。
- `plan_shipment('德国',300kg,120×80×60×10,3 万,'9403600000','lcl')`：德迅 LCL，10,562.9 元，
  47.5–61 天，缺 EORI / CE / 熏蒸 / 原产地证。
- HTTP：`/` 200（版本占位已替换）、`/api/stats`（11/13/9/17）、`/api/quote`、`/api/plan`、
  `/api/clearance`、`/api/export`（写盘成功）、`/api/duty`、`/api/carriers`、`/api/config`、
  `/api/quotes`、`/api/ask`（plan/quote/clearance/summarizer 路由均命中）。
- 前端 `node --check ui/app.js` 通过。

### 已知限制
- 运价为规则模拟，非实时船司/货代报价；税则为品类×国家简化矩阵；全系统人民币计价，不做汇率换算。
- 未安装 `openai` 或无 `LLM_API_KEY` 时 LLM ReAct 不可用，全部走 classic 兜底（功能完整）。

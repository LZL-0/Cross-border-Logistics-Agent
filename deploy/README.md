# 部署说明（前后端分离 / 后端上服务器）

前端是纯静态文件（`frontend/`），后端是 FastAPI（`server.py`）。两边可以同域也可以跨域，切换只改两处配置：

| 场景 | 前端 `config.js` | 后端 `.env` |
|---|---|---|
| 同域（nginx 托管前端 + 反代 /api） | `apiBase: ""` | `SERVE_FRONTEND=0`（可选） |
| 跨域（前端 CDN，后端 api 域名） | `apiBase: "https://api.example.com"` | `SERVE_FRONTEND=0`、`CORS_ORIGINS=https://前端域名` |
| 本机调试（前后端同进程） | `apiBase: ""` | `SERVE_FRONTEND=1` |

## 1. 上传与装依赖

Windows 本地打包，用项目自带脚本（只打代码和资源，虚拟环境/缓存/git 都排除）：

```powershell
cd C:\Users\LZL\Desktop\跨境物流引擎
.\deploy\打包上传.ps1                                  # 产物在 dist\logistics-engine-<时间>.tar.gz
.\deploy\打包上传.ps1 -Remote root@1.2.3.4:/tmp/       # 顺便 scp 上传
```

需要把本机的历史数据（报价、审批、账户）一起带走时加 `-WithData`；默认不带，服务器会从空白开始，
超级管理员按 `.env` 里的 `SUPER_ADMIN_*` 重新生成。

手工打包等价于：

```bash
tar -czf logistics-engine.tar.gz server.py config.py requirements.txt .env.example \
  logistics_agent frontend deploy debug_kit data/knowledge
```

服务器上：

```bash
sudo mkdir -p /opt/logistics-engine
sudo tar -xzf /tmp/logistics-engine-*.tar.gz -C /opt/logistics-engine
cd /opt/logistics-engine
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 2. 后端配置 `.env`

```ini
HOST=127.0.0.1
PORT=8000
SERVE_FRONTEND=0                 # 生产不托管前端
CORS_ORIGINS=https://logi.example.com   # 跨域前端域名；同域留空
DEBUG_TOOLKIT=0                  # 关掉 /api/debug 调试平面
LLM_API_KEY=...
AGENT_PERMISSION_MODE=plan
TOOL_NET_POLICY=allowlist
TOOL_NET_ALLOWLIST=...
```

首次启动仍会自动建超级管理员：把 `SUPER_ADMIN_USER` / `SUPER_ADMIN_PASSWORD` 写进 `.env`，
不要把 `data/accounts/bootstrap_secret.txt` 传到服务器。

## 3. 起服务

```bash
sudo cp deploy/logistics-engine.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now logistics-engine
sudo systemctl status logistics-engine
journalctl -u logistics-engine -f
```

> `--workers 1` 是有意为之：会话预算、审批缓存都是进程内的，多 worker 会让同一会话的预算翻倍、
> 登录失败计数失效。要扩并发，优先在前面加 nginx 缓存，而不是加 worker。

## 4. 前端

```bash
sudo mkdir -p /var/www/logistics-engine
sudo cp -r frontend /var/www/logistics-engine/
# 跨域时改 frontend/config.js 的 apiBase；同域保持 ""
sudo cp deploy/nginx.conf /etc/nginx/sites-available/logistics-engine
sudo ln -s /etc/nginx/sites-available/logistics-engine /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d logi.example.com      # HTTPS
```

## 5. 上线前检查

- [ ] 只暴露 nginx 的 443，后端 8000 只监听 127.0.0.1（`ss -lntp | grep 8000`）
- [ ] `DEBUG_TOOLKIT=0`，`/debug` 返回 404
- [ ] `SERVE_FRONTEND=0`，后端根路径只返回一段 JSON
- [ ] `CORS_ORIGINS` 只填真实前端域名，不要填 `*`
- [ ] HTTPS 已启用（token 走 `X-Auth-Token` 头，明文 HTTP 会泄露）
- [ ] 超级管理员口令已改成强口令，`bootstrap_secret.txt` 未上传
- [ ] `data/` 目录对服务用户可写（审批、报价、遥测都在这里落盘）
- [ ] 备份：`data/` 整目录 + `.env`，建议每日快照

## 6. 结构与端口

```
浏览器 ──HTTPS──> nginx :443 ──┬─ /            → /var/www/.../frontend（静态）
                              └─ /api/*       → 127.0.0.1:8000（uvicorn，仅本机）
```

跨域时把中间那层换成两个域名，后端只开 `CORS_ORIGINS` 里的来源；写操作仍受 `_origin_guard` 兜底，
没有 Origin 的服务端调用（脚本、监控）不受影响。

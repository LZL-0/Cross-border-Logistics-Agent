# 打包后端（+前端静态页、部署配置）成一个 tar.gz，供上传到服务器
# 用法：
#   .\deploy\打包上传.ps1                       # 只打包，产物在 dist\
#   .\deploy\打包上传.ps1 -Remote root@1.2.3.4:/opt/   # 打包并 scp 到服务器
#   .\deploy\打包上传.ps1 -WithData             # 额外带上 data\ 里的历史数据（报价/审批/账户）

param(
    [string]$Remote = '',
    [switch]$WithData
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $dist | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$out = Join-Path $dist "logistics-engine-$stamp.tar.gz"

# 只打运行需要的代码与资源；虚拟环境、缓存、git、tests 都不打
$items = @(
    'server.py', 'config.py', 'requirements.txt', '.env.example',
    'README.md', 'struct.md', 'CHANGELOG.md',
    'logistics_agent', 'frontend', 'deploy', 'debug_kit',
    'data/knowledge'
)
if ($WithData) { $items += 'data/accounts', 'data/approvals', 'data/quotes', 'data/telemetry' }

Push-Location $root
try {
    tar -czf $out `
        --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' `
        --exclude='*.log' `
        @items
    if ($LASTEXITCODE -ne 0) { throw "tar 打包失败，退出码 $LASTEXITCODE" }
} finally {
    Pop-Location
}

$size = '{0:N1} MB' -f ((Get-Item $out).Length / 1MB)
Write-Host "已打包：$out（$size）"

if (-not $Remote) {
    Write-Host ''
    Write-Host '下一步（服务器上）：'
    Write-Host "  scp `"$out`" <用户>@<服务器>:/tmp/"
    exit 0
}

Write-Host "上传到 $Remote ..."
scp $out $Remote
if ($LASTEXITCODE -ne 0) { throw "scp 失败，退出码 $LASTEXITCODE（先确认 ssh 免密或能交互输密码）" }
Write-Host '上传完成。服务器上解包：'
Write-Host "  sudo mkdir -p /opt/logistics-engine && sudo tar -xzf /tmp/$(Split-Path $out -Leaf) -C /opt/logistics-engine"

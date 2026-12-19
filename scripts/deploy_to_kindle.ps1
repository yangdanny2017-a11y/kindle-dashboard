<#
.SYNOPSIS
  一键部署 screensaver_sync.koplugin 到 Kindle Voyage（USB 盘符或 KOReader SSH 2222）

.DESCRIPTION
  安全红线：仅向 /mnt/us/koreader/ 用户区复制插件并创建 screensavers 目录，
  绝不触碰根分区或任何系统文件。

.EXAMPLE
  .\scripts\deploy_to_kindle.ps1
  .\scripts\deploy_to_kindle.ps1 -DriveLetter E
  .\scripts\deploy_to_kindle.ps1 -Mode ssh -KindleHost 192.168.1.50
#>

param(
    [ValidateSet("usb", "ssh")]
    [string]$Mode = "usb",
    [string]$DriveLetter = "",
    [string]$KindleHost = "",
    [int]$SshPort = 2222,
    [string]$SshUser = "root"
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$PluginSrc = Join-Path $RepoRoot "koreader_plugin\screensaver_sync.koplugin"

if (-not (Test-Path (Join-Path $PluginSrc "main.lua"))) {
    throw "未找到插件源文件：$PluginSrc\main.lua"
}

function Find-KindleDrive {
    param([string]$Preferred)
    if ($Preferred) {
        $d = $Preferred.TrimEnd(":", "\") + ":\"
        if (Test-Path (Join-Path $d "koreader")) { return $d }
        throw "指定盘符 $d 下未检测到 koreader 目录。"
    }
    $vols = Get-Volume | Where-Object { $_.DriveLetter -and ($_.FileSystemLabel -match "Kindle" -or (Test-Path "$($_.DriveLetter):\koreader")) }
    foreach ($v in $vols) {
        $root = "$($v.DriveLetter):\"
        if (Test-Path (Join-Path $root "koreader")) {
            return $root
        }
    }
    return $null
}

if ($Mode -eq "usb") {
    $kindleRoot = Find-KindleDrive -Preferred $DriveLetter
    if (-not $kindleRoot) {
        Write-Host "[错误] 未自动检测到已挂载的 Kindle 盘符（需存在 koreader 目录）。" -ForegroundColor Red
        Write-Host "请插好 USB 数据线并确保 Kindle 进入 U 盘模式，或通过 -DriveLetter 指定盘符，例如："
        Write-Host "  .\scripts\deploy_to_kindle.ps1 -DriveLetter E"
        exit 1
    }

    $pluginDst = Join-Path $kindleRoot "koreader\plugins\screensaver_sync.koplugin"
    $ssDir = Join-Path $kindleRoot "koreader\screensavers"

    Write-Host "[1/3] 检测到 Kindle 盘符：$kindleRoot" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $pluginDst | Out-Null
    New-Item -ItemType Directory -Force -Path $ssDir | Out-Null

    Write-Host "[2/3] 正在同步插件文件到 $pluginDst ..." -ForegroundColor Cyan
    Copy-Item -Path (Join-Path $PluginSrc "*") -Destination $pluginDst -Recurse -Force

    Write-Host "[3/3] 核验部署结果 ..." -ForegroundColor Cyan
    $mainDst = Join-Path $pluginDst "main.lua"
    $metaDst = Join-Path $pluginDst "_meta.lua"
    if ((Test-Path $mainDst) -and (Test-Path $metaDst)) {
        $mainLen = (Get-Item $mainDst).Length
        Write-Host "[完成] 部署成功！main.lua ($mainLen bytes)" -ForegroundColor Green
        Write-Host ""
        Write-Host "后续步骤："
        Write-Host "  1. 安全弹出 Kindle 盘符。"
        Write-Host "  2. 打开 KOReader，进入「工具 → 看板屏保同步 → 设置图片直链 URL」。"
        Write-Host "  3. 进入「设置 → 屏幕 → 屏保」选择自定义图片目录：/mnt/us/koreader/screensavers/"
        Write-Host "  4. 改完设置后请【正常退出一次 KOReader】，确保配置落盘！"
    } else {
        throw "部署校验失败：目标缺少 main.lua 或 _meta.lua。"
    }
}
else {
    if (-not $KindleHost) {
        throw "SSH 模式必须指定 -KindleHost <Kindle局域网IP>，例如：-KindleHost 192.168.1.50"
    }
    Write-Host "[SSH] 正在向 ${SshUser}@${KindleHost}:${SshPort} 推送插件（使用 ssh-rsa 兼容老固件）..." -ForegroundColor Cyan
    $sshOpts = @(
        "-p", "$SshPort",
        "-o", "HostKeyAlgorithms=+ssh-rsa",
        "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o", "StrictHostKeyChecking=accept-new"
    )
    $scpOpts = @(
        "-P", "$SshPort",
        "-o", "HostKeyAlgorithms=+ssh-rsa",
        "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o", "StrictHostKeyChecking=accept-new",
        "-r"
    )

    & ssh @sshOpts "${SshUser}@${KindleHost}" "mkdir -p /mnt/us/koreader/plugins/screensaver_sync.koplugin /mnt/us/koreader/screensavers"
    if ($LASTEXITCODE -ne 0) { throw "SSH 创建目录失败，请确认 KOReader 内置 SSH 服务已开启。" }

    & scp @scpOpts $PluginSrc "${SshUser}@${KindleHost}:/mnt/us/koreader/plugins/"
    if ($LASTEXITCODE -ne 0) { throw "SCP 上传失败。" }

    & ssh @sshOpts "${SshUser}@${KindleHost}" "ls -lh /mnt/us/koreader/plugins/screensaver_sync.koplugin/main.lua"
    if ($LASTEXITCODE -ne 0) { throw "远端校验 main.lua 失败。" }

    Write-Host "[完成] SSH 无线部署并校验成功！请重启 KOReader 加载插件。" -ForegroundColor Green
}

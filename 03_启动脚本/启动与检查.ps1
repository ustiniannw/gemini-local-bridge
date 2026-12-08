param([switch]$Prepare, [switch]$Verify, [switch]$Public, [switch]$Direct,
      [switch]$Menu, [switch]$Status, [switch]$Stop, [switch]$LocalOnly, [switch]$Preflight)
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$packageRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $packageRoot
$configPath = Join-Path $packageRoot '02_配置文件\本机配置.json'

function Find-Python($configuredPath) {
    if ($configuredPath -and (Test-Path -LiteralPath $configuredPath -PathType Leaf)) { return $configuredPath }
    $command = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($command -and $command.Source -notmatch '\\Microsoft\\WindowsApps\\') { return $command.Source }
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        $found = & $launcher.Source -3 -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0) { return $found }
    }
}

function Get-ManagedProcesses {
    $proxyFile = Join-Path $packageRoot '04_运行程序\MCP兼容代理.py'
    $tokenFile = Join-Path $packageRoot '02_配置文件\隧道密钥.txt'
    foreach ($candidate in (Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe' OR Name='cloudflared.exe'")) {
        $ownedPath = if ($candidate.Name -eq 'cloudflared.exe') { $tokenFile } else { $proxyFile }
        $argument = '(?i)(?:^|\s)(?:' + [regex]::Escape('"' + $ownedPath + '"') + '|' + [regex]::Escape($ownedPath) + ')(?=\s|$)'
        if ($candidate.CommandLine -and $candidate.CommandLine -match $argument) {
            [pscustomobject]@{ Role=$(if ($candidate.Name -eq 'cloudflared.exe') {'隧道'} else {'兼容代理'}); ProcessId=$candidate.ProcessId; CreationDate=$candidate.CreationDate }
        }
    }
}

if ($Menu) {
    do {
        Write-Host "`nGemini 本地连接 · 控制台" -ForegroundColor Cyan
        Write-Host '1 启动连接   2 查看状态   3 检查本机   4 检查公网'
        Write-Host '5 停止本目录代理与隧道   6 准备依赖   7 公网直连检查   8 首次部署检查   0 退出'
        $choice = Read-Host '输入数字'
        try {
            switch ($choice) {
                '1' { & $PSCommandPath }
                '2' { & $PSCommandPath -Status }
                '3' { & $PSCommandPath -Verify }
                '4' { & $PSCommandPath -Verify -Public }
                '5' { & $PSCommandPath -Stop }
                '6' { & $PSCommandPath -Prepare }
                '7' { & $PSCommandPath -Verify -Public -Direct }
                '8' { & $PSCommandPath -Preflight }
                '0' { }
                default { Write-Host '请输入 0～8。' }
            }
        } catch {
            Write-Host $_.Exception.Message -ForegroundColor Red
            Write-Host '操作未完成。查看 README.md 与运行日志，不要公开凭据。'
        }
    } while ($choice -ne '0')
    return
}
if ($Preflight) {
    $checks = [System.Collections.Generic.List[object]]::new()
    function Add-Check($Name, $State, $Advice) {
        $checks.Add([pscustomobject]@{ Name=$Name; State=$State; Advice=$Advice })
        Write-Host ("[{0}] {1}: {2}" -f $State, $Name, $Advice)
    }
    Write-Host '首次部署检查（只读；不安装、不启动服务、不请求公网）' -ForegroundColor Cyan
    if ([Environment]::Is64BitOperatingSystem -and $env:PROCESSOR_ARCHITECTURE -ne 'ARM64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'ARM64') {
        Add-Check 'Windows 架构' 'OK' '目标为 Windows x64；其他电脑仍需各自验收实际连接。'
    } else { Add-Check 'Windows 架构' 'FAIL' '请使用 Windows x64；附带程序不是原生 ARM 或 32 位发行包。' }
    $config = $null
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
        Add-Check '本机配置' 'FAIL' '缺失。先选菜单 6 准备，再编辑 02_配置文件/本机配置.json。'
    } else {
        $parsedConfig = $false
        try { $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json; $parsedConfig = $true }
        catch { Add-Check '本机配置' 'FAIL' 'JSON 无法解析，请在本地修复 02_配置文件/本机配置.json；不显示内容。' }
        if ($parsedConfig -and $config -isnot [pscustomobject]) {
            Add-Check '本机配置' 'FAIL' '必须是 JSON 对象。'
            $config = $null
        }
    }
    $python = $null
    if ($config -and $config.python_exe) {
        if ($config.python_exe -is [string] -and (Test-Path -LiteralPath $config.python_exe -PathType Leaf)) { $python = $config.python_exe }
    } else { $python = Find-Python '' }
    $pythonReady = $false
    if ($python) {
        try {
            $versionLines = & $python -I -S -B -c 'import json,sys; print(json.dumps(dict(ok=sys.version_info >= (3,10), version=list(sys.version_info[:3]))))' 2>$null
            if ($LASTEXITCODE -eq 0) {
                $version = ($versionLines -join "`n") | ConvertFrom-Json
                $pythonReady = $version.ok
            }
        } catch { $pythonReady = $false } # External interpreter failed; report below, without exception data.
    }
    if ($pythonReady) { Add-Check 'Python' 'OK' ('Python ' + ($version.version -join '.') + '；本次检查禁用系统与用户第三方包目录。') }
    else { Add-Check 'Python' 'FAIL' '安装 Python 3.10+ 或将 python_exe 设为有效解释器；已填的无效路径不会被静默替代。' }
    $snapshot = $null
    if ($pythonReady) {
        try {
            $statusLines = & $python -I -S -B (Join-Path $packageRoot '04_运行程序\本机设置.py') --status 2>$null
            if ($LASTEXITCODE -eq 0) { $snapshot = ($statusLines -join "`n") | ConvertFrom-Json }
        } catch { $snapshot = $null } # Keep collecting prerequisite failures.

        if ($snapshot -and $snapshot.config -eq 'valid') { Add-Check '本机配置' 'OK' '配置字段有效。' }
        elseif (-not @($checks | Where-Object { $_.Name -eq '本机配置' -and $_.State -eq 'FAIL' }).Count) { Add-Check '本机配置' 'FAIL' '配置字段无效，请核对端口整数、端口互不相同、路径字符串及 tunnel_mode。' }
    } elseif ($config) { Add-Check '本机配置' 'WARN' 'JSON 可解析；字段校验需有效 Python 3.10+。' }
    $dependencies = Join-Path $packageRoot '04_运行程序\代理依赖'
    if (-not (Test-Path -LiteralPath (Join-Path $dependencies 'urllib3\__init__.py') -PathType Leaf)) {
        Add-Check '私有依赖' 'FAIL' '缺少 urllib3。选菜单 6 或完整解压匹配运行包。'
    } elseif (-not $pythonReady) { Add-Check '私有依赖' 'WARN' '文件存在；版本及导入检查需有效 Python。' }
    else {
        $dependencyVersion = $null
        try {
            $dependencyVersion = & $python -I -S -B -c 'import pathlib,sys; root=pathlib.Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root)); import urllib3; assert pathlib.Path(urllib3.__file__).resolve().is_relative_to(root); print(urllib3.__version__)' $dependencies 2>$null
        } catch { $dependencyVersion = $null } # Report a failed private import below.
        if ($LASTEXITCODE -eq 0 -and $dependencyVersion -eq '2.8.0') { Add-Check '私有依赖' 'OK' 'urllib3 2.8.0 从本包目录导入，不依赖全局包。' }
        else { Add-Check '私有依赖' 'FAIL' '私有 urllib3 导入或版本检查失败。换用匹配运行包，或修复本目录私有依赖。' }
    }
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)
    if ($snapshot -and $snapshot.config -eq 'valid') {
        $bridgeListeners = @($listeners | Where-Object { $_.LocalPort -eq $config.bridge_port -and $_.LocalAddress -in @('127.0.0.1','0.0.0.0') })
        $bridge = if ($config.bridge_exe) { $config.bridge_exe } else { '' }
        if ($bridge -and -not [System.IO.Path]::IsPathRooted($bridge)) { $bridge = Join-Path $packageRoot $bridge }
        if ($bridge -and (Test-Path -LiteralPath $bridge -PathType Leaf)) {
            Add-Check 'Bridge 程序路径' 'OK' '配置指向的程序存在；请保留完整发行包。本检查不确认 DLL/资源完整性。'
        } elseif ($bridgeListeners.Count) {
            Add-Check 'Bridge 程序路径' 'WARN' '配置指向的程序缺失；当前有服务监听。为重启后启动补填 bridge_exe。'
        } else { Add-Check 'Bridge 程序路径' 'FAIL' '未找到程序。启动完整 Bridge，或将 bridge_exe 设为真实路径。' }
        if ($bridgeListeners.Count) { Add-Check 'Bridge 端口' 'OK' ('Port ' + $config.bridge_port + ' 正在监听；请运行本机诊断核对 MCP 服务。') }
        else { Add-Check 'Bridge 端口' 'WARN' ('Port ' + $config.bridge_port + ' 未监听。请启动 Bridge；本检查不启动服务。') }
        $proxyListeners = @($listeners | Where-Object LocalPort -eq $config.proxy_port)
        if (-not $proxyListeners.Count) { Add-Check '代理端口' 'OK' ('Port ' + $config.proxy_port + ' 在本次检查时可用。') }
        else {
            $owned = @(Get-ManagedProcesses | Where-Object Role -eq '兼容代理' | Select-Object -ExpandProperty ProcessId)
            if (@($proxyListeners | Where-Object { $_.OwningProcess -notin $owned }).Count) {
                Add-Check '代理端口' 'FAIL' ('Port ' + $config.proxy_port + ' 被其他进程占用。处理冲突，或同时修改 proxy_port 与公网转发。')
            } else { Add-Check '代理端口' 'OK' ('Port ' + $config.proxy_port + ' 已由本目录代理使用。') }
        }
        if ($snapshot.tunnel_mode -eq 'external') {
            Add-Check '公网接入' 'WARN' 'external 模式：需独立运行自己的 HTTPS 隧道/反向代理，不要求 Cloudflare token/客户端。'
        } else {
            $cloudflared = Join-Path $packageRoot '04_运行程序\隧道客户端\cloudflared.exe'
            if ($config.cloudflared_exe) {
                $cloudflared = $config.cloudflared_exe
                if (-not [System.IO.Path]::IsPathRooted($cloudflared)) { $cloudflared = Join-Path $packageRoot $cloudflared }
            } elseif (-not (Test-Path -LiteralPath $cloudflared -PathType Leaf)) {
                $tunnelCommand = Get-Command cloudflared.exe -ErrorAction SilentlyContinue
                if ($tunnelCommand) { $cloudflared = $tunnelCommand.Source }
            }
            if (Test-Path -LiteralPath $cloudflared -PathType Leaf) { Add-Check '隧道客户端' 'OK' '已找到 cloudflared 文件；尚未检查连接器注册。' }
            else { Add-Check '隧道客户端' 'FAIL' '缺少 cloudflared。完整解压运行包，或配置 cloudflared_exe/PATH。' }
            if ($snapshot.token -eq 'present') { Add-Check '隧道 token' 'OK' 'token 文件非空；尚未验证服务商认证。' }
            else { Add-Check '隧道 token' 'FAIL' 'token 文件缺失、为空、不可读或包含空白。请在本地只保存 connector token。' }
        }
    } else { Add-Check 'Bridge / 端口 / 公网接入' 'WARN' '配置字段或 Python 未就绪，暂无法检查。请为当前电脑填写 bridge_exe 和端口。' }
    if ($snapshot -and $snapshot.url -eq 'valid') { Add-Check 'Gemini 专用链接' 'OK' '完整链接格式有效；不显示凭据，尚未验证认证。' }
    else { Add-Check 'Gemini 专用链接' 'FAIL' '缺失、无效或尚无法检查。将 Bridge 复制的完整 HTTPS 专用链接保存在 02_配置文件/Gemini连接地址.txt。' }
    $failed = @($checks | Where-Object State -eq 'FAIL').Count
    $warnings = @($checks | Where-Object State -eq 'WARN').Count
    Write-Host ("汇总：{0} 个阻塞项，{1} 个提醒项。" -f $failed, $warnings)
    Write-Host '修复后依次完成本机诊断、公网诊断、Gemini 实际工具/文件验收。本检查不确认账号入口或公网连通。'
    if ($failed) { throw '首次部署检查发现阻塞项，请按上方完整列表处理；未修改任何配置。' }
    return
}

if ($Status) {
    $managed = @(Get-ManagedProcesses)
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)
    $hint = $null
    try {
        if (Test-Path -LiteralPath $configPath -PathType Leaf) {
            $hint = (Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json).python_exe
            if ($hint -isnot [string]) { $hint = $null }
        }
    } catch { $hint = $null } # Diagnostic only; never print malformed JSON values.
    $statusPython = Find-Python $hint
    $snapshot = $null
    if ($statusPython) {
        $statusLines = & $statusPython -B (Join-Path $packageRoot '04_运行程序\本机设置.py') --status 2>$null
            if ($LASTEXITCODE -eq 0) { $snapshot = ($statusLines -join "`n") | ConvertFrom-Json }
    }
    if ($snapshot) {
        $states = @{ missing='缺失'; empty='空文件'; invalid='格式错误'; valid='格式有效';
                     unreadable='无法读取'; present='非空（尚未验证服务商认证）'; not_needed='本模式不需要' }
        Write-Host ('本机配置：' + $states[$snapshot.config])
        Write-Host ('Gemini连接地址.txt：' + $states[$snapshot.url])
        Write-Host ('隧道密钥.txt：' + $states[$snapshot.token])
        if ($snapshot.config -eq 'valid') {
            $bridgeReady = @($listeners | Where-Object { $_.LocalPort -eq $snapshot.bridge_port -and $_.LocalAddress -in @('127.0.0.1','0.0.0.0') }).Count -gt 0
            Write-Host ('Bridge 端口 ' + $snapshot.bridge_port + ': ' + $(if ($bridgeReady) {'监听中（实际调用未检查）'} else {'未监听'}))
        } else { Write-Host 'Bridge 端口：无法判定（请修复配置；仍可停止本目录连接）' }
    } else {
        Write-Host '配置与凭据：未检查（缺少 Python 3.10+ 或检查程序失败）；停止功能仍可用。'
    }
    $ownProxy = @($managed | Where-Object Role -eq '兼容代理' | Select-Object -ExpandProperty ProcessId)
    $ownedListeners = @($listeners | Where-Object { $_.OwningProcess -in $ownProxy })
    if ($snapshot -and $snapshot.config -eq 'valid') {
        $proxyListener = @($listeners | Where-Object LocalPort -eq $snapshot.proxy_port)
        Write-Host ('本目录兼容代理：' + $(if (@($proxyListener | Where-Object { $_.OwningProcess -in $ownProxy }).Count) {'监听中'} elseif ($proxyListener.Count) {'端口被其他程序占用'} elseif ($ownProxy.Count) {'进程存在但未监听'} else {'未启动'}))
    } else {
        Write-Host ('本目录兼容代理：' + $(if ($ownedListeners.Count) {'监听中（无法核对配置端口）'} elseif ($ownProxy.Count) {'进程存在但未监听'} else {'未启动'}))
    }
    Write-Host ('本目录隧道：' + $(if ($snapshot -and $snapshot.tunnel_mode -eq 'external') {'外部模式，请独立检查'} elseif (@($managed | Where-Object Role -eq '隧道').Count) {'进程运行中（公网未检查）'} else {'未启动'}))
    Write-Host '本机调用：未检查，请使用本机检查；公网 HTTPS：未检查，请使用公网检查。'
    Write-Host '状态页只读、不显示凭据值；格式有效或进程存在不代表认证、网页授权或文件读写成功。'
    return
}
if ($Stop) {
    $managed = @(Get-ManagedProcesses)
    foreach ($entry in ($managed | Sort-Object Role -Descending)) {
        $current = Get-CimInstance Win32_Process -Filter "ProcessId=$($entry.ProcessId)" -ErrorAction SilentlyContinue
        if ($current -and $current.CreationDate -eq $entry.CreationDate) {
            Stop-Process -Id $entry.ProcessId -ErrorAction Stop
            Write-Host ('已停止本目录' + $entry.Role + '，PID ' + $entry.ProcessId)
        }
    }
    if (-not $managed.Count) { Write-Host '本目录没有运行中的代理或隧道。' }
    Write-Host 'Bridge 共享服务、系统代理和其他目录的服务保持运行。'
    return
}
if ($Prepare -and $Verify) { throw 'Choose preparation or verification, not both.' }
if (-not (Test-Path -LiteralPath $configPath)) {
    Copy-Item -LiteralPath (Join-Path $packageRoot '02_配置文件\本机配置_示例.json') -Destination $configPath
    Write-Host 'Created local configuration; adjust paths if needed. Never commit this file.'
}
try {
    $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
} catch {
    throw '本机配置无法读取为 JSON，内容不显示。修复 02_配置文件/本机配置.json；管理菜单、状态和停止入口仍可使用。'
}
foreach ($key in @('bridge_port', 'proxy_port')) {
    $port = $config.$key
    if (($port -isnot [int] -and $port -isnot [long]) -or $port -lt 1 -or $port -gt 65535) {
        throw "$key must be an integer from 1 to 65535."
    }
}
if ($config.bridge_port -eq $config.proxy_port) { throw 'Bridge and proxy must use different ports.' }
$tunnelMode = if ($config.tunnel_mode) { $config.tunnel_mode } else { 'cloudflare' }
if ($tunnelMode -notin @('cloudflare', 'external')) { throw 'tunnel_mode must be cloudflare or external.' }
$python = $config.python_exe
if (-not $python) {
    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand -and $pythonCommand.Source -notmatch '\\Microsoft\\WindowsApps\\') {
        $python = $pythonCommand.Source
    } else {
        $pyCommand = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($pyCommand) {
            $python = & $pyCommand.Source -3 -c 'import sys; print(sys.executable)'
            if ($LASTEXITCODE -ne 0) { throw 'Python launcher failed. Set python_exe in 02_配置文件/本机配置.json.' }
        }
    }
}
if (-not $python -or -not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Install Python 3.10+ and set python_exe in 02_配置文件/本机配置.json to its full executable path.'
}
& $python -B -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ required"'
if ($LASTEXITCODE -ne 0) { throw 'Python version check failed.' }
if ($Prepare) {
    $dependencies = Join-Path $packageRoot '04_运行程序\代理依赖'
    $installed = Join-Path $dependencies 'urllib3\__init__.py'
    if (-not (Test-Path -LiteralPath $installed)) {
        & $python -m pip install --disable-pip-version-check --no-compile --no-deps --target $dependencies -r (Join-Path $packageRoot 'requirements.txt')
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check pip, network and proxy settings; see 01_使用指南/从零开始部署指南.md.' }
    }
    $dependencyVersion = & $python -I -S -B -c 'import pathlib,sys; root=pathlib.Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root)); import urllib3; assert pathlib.Path(urllib3.__file__).resolve().is_relative_to(root); print(urllib3.__version__)' $dependencies
    if ($LASTEXITCODE -ne 0 -or $dependencyVersion -ne '2.8.0') { throw 'Local dependency version does not match requirements.txt. Check 04_运行程序/代理依赖; do not mix versions.' }
    Write-Host "urllib3 $dependencyVersion"
    Write-Host 'Dependencies ready. Choose cloudflare or external mode, configure Bridge and save the complete Gemini URL.'
    return
}
if ($Verify) {
    $checkArguments = @('-B', (Join-Path $packageRoot '04_运行程序\连接验证.py'))
    if ($Public) { $checkArguments += '--public' }
    if ($Direct) { $checkArguments += '--direct' }
    & $python @checkArguments
    if ($LASTEXITCODE -ne 0) { throw 'MCP verification failed. See the error above.' }
    return
}

$bridge = if ($config.bridge_exe) { $config.bridge_exe } else { '' }
if (-not [System.IO.Path]::IsPathRooted($bridge)) { $bridge = Join-Path $packageRoot $bridge }
$runtime = Join-Path $packageRoot '04_运行程序'
$cloudflared = Join-Path $runtime '隧道客户端\cloudflared.exe'
if ($config.cloudflared_exe) {
    $cloudflared = $config.cloudflared_exe
    if (-not [System.IO.Path]::IsPathRooted($cloudflared)) { $cloudflared = Join-Path $packageRoot $cloudflared }
} elseif (-not (Test-Path -LiteralPath $cloudflared)) {
    $tunnelCommand = Get-Command cloudflared.exe -ErrorAction SilentlyContinue
    if ($tunnelCommand) { $cloudflared = $tunnelCommand.Source }
}
$proxy = Join-Path $runtime 'MCP兼容代理.py'
$token = Join-Path $packageRoot '02_配置文件\隧道密钥.txt'
$requiredFiles = @($proxy, (Join-Path $runtime '代理依赖\urllib3\__init__.py'))
if ($tunnelMode -eq 'cloudflare' -and -not $LocalOnly) { $requiredFiles += @($cloudflared, $token) }
foreach ($required in $requiredFiles) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) { throw "Missing required file: $required" }
}
& $python -B (Join-Path $runtime '本机设置.py')
if ($LASTEXITCODE -ne 0) { throw 'Fix local configuration / Gemini URL before starting.' }
if ($tunnelMode -eq 'cloudflare' -and -not $LocalOnly -and -not (Get-Content -LiteralPath $token -Raw -Encoding UTF8).Trim()) { throw '02_配置文件/隧道密钥.txt 为空。' }
$logs = Join-Path $packageRoot '运行日志'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

function Wait-Listener($port) {
    $deadline = (Get-Date).AddSeconds(30)
    do {
        if (Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $port) { return }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    throw "Port $port did not start within 30 seconds. Check logs and the Bridge desktop app."
}

$bridgeListener = Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $config.bridge_port | Select-Object -First 1
if (-not $bridgeListener) {
    if (-not (Test-Path -LiteralPath $bridge -PathType Leaf)) { throw 'Bridge is not listening. Start your complete Bridge installation, or set bridge_exe to its actual path.' }
    Start-Process -FilePath $bridge -ArgumentList '--ensure-service' -WindowStyle Hidden
    Wait-Listener $config.bridge_port
}
Write-Host "Bridge listening: $($config.bridge_port)."
$proxyListener = Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $config.proxy_port | Select-Object -First 1
if ($proxyListener) {
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($proxyListener.OwningProcess)"
    if (-not $owner.CommandLine -or -not $owner.CommandLine.Contains($proxy)) {
        throw "Proxy port $($config.proxy_port) is used by another process. Resolve that conflict or change 02_配置文件/本机配置.json and Cloudflare ingress together."
    }
} else {
    Start-Process -FilePath $python -ArgumentList "-S -B `"$proxy`"" -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logs 'proxy.stdout.log') `
        -RedirectStandardError (Join-Path $logs 'proxy.stderr.log')
    Wait-Listener $config.proxy_port
}
Write-Host "Compatibility proxy listening: $($config.proxy_port)."
if ($LocalOnly) {
    Write-Host '本机模式：代理已准备，未启动公网隧道。'
    return
}
if ($tunnelMode -eq 'external') {
    Write-Host "External tunnel mode: point your HTTPS service to http://127.0.0.1:$($config.proxy_port)."
    Write-Host 'No cloudflared or Cloudflare token needed. Run 03_启动脚本/检查本机连接.cmd and 03_启动脚本/检查公网连接.cmd.'
    return
}
$existingTunnel = Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" | Where-Object { $_.ExecutablePath -eq $cloudflared -and $_.CommandLine -and $_.CommandLine.Contains($token) }
if (-not $existingTunnel) {
    $tunnelArguments = "tunnel --no-autoupdate --logfile `"$(Join-Path $logs 'tunnel.log')`" run --token-file `"$token`""
    $startedTunnel = Start-Process -FilePath $cloudflared -ArgumentList $tunnelArguments -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logs 'tunnel.stdout.log') `
        -RedirectStandardError (Join-Path $logs 'tunnel.stderr.log') -PassThru
    Start-Sleep -Seconds 2
    $startedTunnel.Refresh()
    if ($startedTunnel.HasExited) { throw "Cloudflare exited: $($startedTunnel.ExitCode). Read 运行日志\tunnel.stderr.log." }
}
Write-Host 'Cloudflare process running. Wait a few seconds, then test in Gemini.'
Write-Host 'A running process is not proof of public connectivity. Use 03_启动脚本/检查公网连接.cmd and the Gemini tool test.'

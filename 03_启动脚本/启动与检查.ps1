param([switch]$Prepare, [switch]$Verify, [switch]$Public)
$ErrorActionPreference = 'Stop'
$packageRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $packageRoot
$configPath = Join-Path $packageRoot '02_配置文件\本机配置.json'
if (-not (Test-Path -LiteralPath $configPath)) {
    Copy-Item -LiteralPath (Join-Path $packageRoot '02_配置文件\本机配置_示例.json') -Destination $configPath
    Write-Host 'Created local configuration. Adjust Python and Bridge paths if needed; never commit this file.'
}
$config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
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
    $dependencyVersion = & $python -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import urllib3; print(urllib3.__version__)' $dependencies
    if ($LASTEXITCODE -ne 0 -or $dependencyVersion -ne '2.8.0') { throw 'Local dependency version does not match requirements.txt. Check 04_运行程序/代理依赖; do not mix versions.' }
    Write-Host "urllib3 $dependencyVersion"
    Write-Host 'Dependencies ready. Follow the setup guide to configure Bridge, cloudflared, the tunnel token and Gemini URL.'
    return
}
if ($Verify) {
    $checkArguments = @('-B', (Join-Path $packageRoot '04_运行程序\连接验证.py'))
    if ($Public) { $checkArguments += '--public' }
    & $python @checkArguments
    if ($LASTEXITCODE -ne 0) { throw 'MCP verification failed. See the error above.' }
    return
}

$bridge = $config.bridge_exe
if (-not [System.IO.Path]::IsPathRooted($bridge)) { $bridge = Join-Path $packageRoot $bridge }
$runtime = Join-Path $packageRoot '04_运行程序'
$cloudflared = Join-Path $runtime '隧道客户端\cloudflared.exe'
$proxy = Join-Path $runtime 'MCP兼容代理.py'
$token = Join-Path $packageRoot '02_配置文件\隧道密钥.txt'
foreach ($required in @($bridge, $proxy, $cloudflared, $token, (Join-Path $runtime '代理依赖\urllib3\__init__.py'))) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) { throw "Missing required file: $required" }
}
if (-not (Get-Content -LiteralPath $token -Raw -Encoding UTF8).Trim()) { throw '02_配置文件/隧道密钥.txt is empty. Paste your new Cloudflare tunnel token into that file.' }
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
    Start-Process -FilePath $python -ArgumentList "-B `"$proxy`"" -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logs 'proxy.stdout.log') `
        -RedirectStandardError (Join-Path $logs 'proxy.stderr.log')
    Wait-Listener $config.proxy_port
}
Write-Host "Compatibility proxy listening: $($config.proxy_port)."
$existingTunnel = Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" | Where-Object ExecutablePath -eq $cloudflared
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
Write-Host 'A running process is not proof of public connectivity. Use 检查公网连接.cmd and the Gemini tool test.'

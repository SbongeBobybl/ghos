param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VarDir = Join-Path $ProjectRoot 'var'
$CheckScript = Join-Path $PSScriptRoot 'check_forecast_env.py'
New-Item -ItemType Directory -Force -Path $VarDir | Out-Null
$LogFile = Join-Path $VarDir 'forecast_setup.log'
$PointerFile = Join-Path $VarDir 'forecast_python.txt'
$ReadyFile = Join-Path $VarDir 'forecast_ready.flag'

function Log([string]$Message) {
    if ($null -eq $Message) { return }
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Write-Host $Message
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Invoke-LoggedNative([string]$Exe, [string[]]$Args, [string]$FailureMessage) {
    if ([string]::IsNullOrWhiteSpace($Exe)) { throw 'Executable path is empty.' }
    $captured = @(& $Exe @Args 2>&1)
    $code = $LASTEXITCODE
    foreach ($entry in $captured) {
        if ($null -ne $entry) { Log ([string]$entry) }
    }
    if ($code -ne 0) { throw $FailureMessage }
}

function Get-BasePython {
    $candidates = @()
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        $candidates += @{ exe = $py.Source; args = @('-3.14') }
        $candidates += @{ exe = $py.Source; args = @('-3') }
    }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) { $candidates += @{ exe = $python.Source; args = @() } }

    foreach ($c in $candidates) {
        try {
            $captured = @(& $c.exe @($c.args) -c "import sys; assert sys.version_info >= (3,11); print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $captured.Count -gt 0) {
                $candidate = [string]($captured | Select-Object -Last 1)
                if (-not [string]::IsNullOrWhiteSpace($candidate) -and (Test-Path -LiteralPath $candidate.Trim())) {
                    return $candidate.Trim()
                }
            }
        } catch {}
    }
    throw 'No suitable Python 3.11+ interpreter was found.'
}

function Remove-ForecastEnv([string]$EnvDir) {
    if ([string]::IsNullOrWhiteSpace($EnvDir)) { throw 'Refusing to remove an empty forecast environment path.' }
    if (-not (Test-Path -LiteralPath $EnvDir)) { return }
    Log "Removing old forecast environment: $EnvDir"
    try {
        Remove-Item -LiteralPath $EnvDir -Recurse -Force -ErrorAction Stop
    } catch {
        Start-Sleep -Milliseconds 500
        $quoted = '"' + $EnvDir + '"'
        $null = & cmd.exe /d /c "rmdir /s /q $quoted" 2>&1
    }
    if (Test-Path -LiteralPath $EnvDir) {
        throw "Forecast environment is locked and cannot be removed: $EnvDir"
    }
}

function Test-ForecastEnv([string]$PythonExe) {
    if ([string]::IsNullOrWhiteSpace($PythonExe)) { return $false }
    if (-not (Test-Path -LiteralPath $PythonExe)) { return $false }
    $captured = @(& $PythonExe $CheckScript 2>&1)
    $code = $LASTEXITCODE
    foreach ($entry in $captured) {
        if ($null -ne $entry) { Log ([string]$entry) }
    }
    return ($code -eq 0)
}

function New-ForecastEnv([string]$BasePython, [string]$EnvDir, [string]$TorchVersion) {
    Remove-ForecastEnv $EnvDir
    Log "Creating short-path forecast environment: $EnvDir"

    Invoke-LoggedNative $BasePython @('-m','venv',$EnvDir) 'Python venv creation failed.'
    $PythonExe = Join-Path $EnvDir 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $PythonExe)) { throw 'Forecast Python executable was not created.' }

    $TmpDir = Join-Path (Split-Path -Parent $EnvDir) 'T'
    New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null
    $env:TEMP = $TmpDir
    $env:TMP = $TmpDir
    $env:PIP_NO_CACHE_DIR = '1'
    $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'

    Log 'Installing packaging tools...'
    Invoke-LoggedNative $PythonExe @('-m','pip','install','--no-cache-dir','--upgrade','pip','setuptools','wheel') 'pip bootstrap failed.'

    Log "Installing torch $TorchVersion from official CPU wheel index..."
    Invoke-LoggedNative $PythonExe @('-m','pip','install','--no-cache-dir','--index-url','https://download.pytorch.org/whl/cpu',"torch==$TorchVersion") "torch $TorchVersion installation failed."

    if (-not (Test-ForecastEnv $PythonExe)) { throw "torch $TorchVersion did not pass LSTM runtime validation." }
    return [string]$PythonExe
}

try {
    Set-Content -LiteralPath $LogFile -Value "V24.6 forecast setup - $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')" -Encoding UTF8
    if (Test-Path -LiteralPath $ReadyFile) { Remove-Item -LiteralPath $ReadyFile -Force }

    $LocalRoot = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'HGP' } else { Join-Path $env:USERPROFILE '.hgp' }
    $EnvDir = Join-Path $LocalRoot 'F'
    New-Item -ItemType Directory -Force -Path $LocalRoot | Out-Null
    $PythonExe = Join-Path $EnvDir 'Scripts\python.exe'

    Log "Project root length: $($ProjectRoot.Length)"
    Log "Forecast env: $EnvDir"
    Log "Forecast env root length: $($EnvDir.Length)"
    Log 'PyTorch stays outside the project tree to avoid Windows long-path installation failures.'

    $healthy = $false
    if (-not $Force) {
        $healthy = Test-ForecastEnv $PythonExe
    }

    if ($healthy) {
        Log 'Existing short-path PyTorch LSTM environment is healthy; reusing it.'
    } else {
        $BasePython = Get-BasePython
        Log "Base Python: $BasePython"
        $installed = $false
        foreach ($version in @('2.13.0+cpu','2.12.1+cpu')) {
            try {
                $candidate = [string](New-ForecastEnv $BasePython $EnvDir $version)
                if ([string]::IsNullOrWhiteSpace($candidate)) { throw 'Installer returned an empty forecast Python path.' }
                if (-not (Test-Path -LiteralPath $candidate)) { throw "Installed forecast Python is missing: $candidate" }
                $PythonExe = $candidate
                $installed = $true
                break
            } catch {
                Log "Attempt $version failed: $($_.Exception.Message)"
                Remove-ForecastEnv $EnvDir
            }
        }
        if (-not $installed) { throw 'All supported PyTorch CPU wheel attempts failed.' }
    }

    if ([string]::IsNullOrWhiteSpace($PythonExe)) { throw 'Forecast Python path is empty after setup.' }
    if (-not (Test-Path -LiteralPath $PythonExe)) { throw "Forecast Python executable does not exist: $PythonExe" }
    if (-not (Test-ForecastEnv $PythonExe)) { throw 'Final PyTorch LSTM validation failed.' }

    Set-Content -LiteralPath $PointerFile -Value $PythonExe -Encoding ASCII
    Set-Content -LiteralPath $ReadyFile -Value "pytorch-lstm-ready-v24.6`n$PythonExe" -Encoding ASCII
    Log "READY: $PythonExe"
    exit 0
} catch {
    $message = if ($_.Exception) { $_.Exception.Message } else { [string]$_ }
    Log "ERROR: $message"
    if (Test-Path -LiteralPath $PointerFile) { Remove-Item -LiteralPath $PointerFile -Force }
    if (Test-Path -LiteralPath $ReadyFile) { Remove-Item -LiteralPath $ReadyFile -Force }
    exit 1
}

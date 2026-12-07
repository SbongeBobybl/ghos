$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$project = Split-Path -Parent $root
$bin = Join-Path $root 'bin'
$out = Join-Path $bin 'hydrogen_grid_engine.exe'
$marker = Join-Path $project 'var\engine_ready_2.0.8.flag'
$expected = 'cpp-native-nsga2-2.0.8'
$cacheDir = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'HydrogenGridPlatform\engine\2.0.8' } else { $null }
$cacheExe = if ($cacheDir) { Join-Path $cacheDir 'hydrogen_grid_engine.exe' } else { $null }
New-Item -ItemType Directory -Force -Path $bin | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $marker) | Out-Null

function Test-Engine([string]$path) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
    try {
        $output = & $path --self-test 2>&1 | Out-String
        return ($LASTEXITCODE -eq 0 -and $output.Contains($expected) -and $output.Contains('intraday_forecast_4h'))
    } catch { return $false }
}

if ((Test-Engine $out) -and (Test-Path -LiteralPath $marker)) {
    Write-Host '[C++] Native engine already ready.'
    exit 0
}

if ($cacheExe -and (Test-Engine $cacheExe)) {
    Write-Host '[C++] Restoring verified engine from user cache.'
    Copy-Item -LiteralPath $cacheExe -Destination $out -Force
    foreach ($dll in @('libc++.dll','libunwind.dll','libssp-0.dll','libwinpthread-1.dll')) {
        $src = Join-Path $cacheDir $dll
        if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $bin $dll) -Force }
    }
    Set-Content -LiteralPath $marker -Value $expected -Encoding ASCII
    exit 0
}

if (Test-Engine $out) {
    Set-Content -LiteralPath $marker -Value $expected -Encoding ASCII
} else {
    if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Force }
    Write-Host '[C++] One-time native build is required.'
    & (Join-Path $root 'build_native_engine.ps1')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (-not (Test-Engine $out)) { throw 'Native engine was built but self-test failed.' }
    Set-Content -LiteralPath $marker -Value $expected -Encoding ASCII
}

if ($cacheDir) {
    New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null
    Copy-Item -LiteralPath $out -Destination $cacheExe -Force
    foreach ($dll in @('libc++.dll','libunwind.dll','libssp-0.dll','libwinpthread-1.dll')) {
        $src = Join-Path $bin $dll
        if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $cacheDir $dll) -Force }
    }
}
Write-Host '[C++] Native engine ready.'
exit 0

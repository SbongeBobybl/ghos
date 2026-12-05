param([switch]$StageOnly)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$src = Join-Path $root 'src\main.cpp'
$inc = Join-Path $root 'third_party'
$bin = Join-Path $root 'bin'
$finalOut = Join-Path $bin 'hydrogen_grid_engine.exe'
$out = Join-Path $bin 'hydrogen_grid_engine.staged.exe'
New-Item -ItemType Directory -Force -Path $bin | Out-Null

function Invoke-Compile([string]$compiler, [string[]]$arguments) {
    Write-Host ('[C++] Compiler: ' + $compiler)
    & $compiler @arguments
    return $LASTEXITCODE
}

# Prefer an already configured local compiler.
$clang = Get-Command clang++.exe -ErrorAction SilentlyContinue
$gpp = Get-Command g++.exe -ErrorAction SilentlyContinue
$cl = Get-Command cl.exe -ErrorAction SilentlyContinue
$compiled = $false
if ($clang) {
    if ((Invoke-Compile $clang.Source @('-std=c++20','-O3','-DNDEBUG','-pthread',("-I" + $inc),$src,'-o',$out)) -eq 0) { $compiled = $true }
} elseif ($gpp) {
    if ((Invoke-Compile $gpp.Source @('-std=c++20','-O3','-DNDEBUG','-pthread',("-I" + $inc),$src,'-o',$out)) -eq 0) { $compiled = $true }
} elseif ($cl) {
    if ((Invoke-Compile $cl.Source @('/nologo','/std:c++20','/O2','/EHsc','/utf-8','/DNDEBUG',("/I" + $inc),$src,("/Fe:" + $out))) -eq 0) { $compiled = $true }
}

if (-not $compiled) {
    $cache = Join-Path $root '.toolchain-cache'
    $zip = Join-Path $cache 'llvm-mingw-20260616-ucrt-x86_64.zip'
    $url = 'https://github.com/mstorsjo/llvm-mingw/releases/download/20260616/llvm-mingw-20260616-ucrt-x86_64.zip'
    New-Item -ItemType Directory -Force -Path $cache | Out-Null
    $portable = Get-ChildItem -LiteralPath $cache -Filter 'clang++.exe' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $portable) {
        Write-Host '[C++] No compiler detected. Downloading portable LLVM-MinGW once...'
        if (-not (Test-Path -LiteralPath $zip)) {
            try {
                Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
            } catch {
                Write-Host '[C++] Invoke-WebRequest failed; trying BITS.'
                Import-Module BitsTransfer -ErrorAction SilentlyContinue
                Start-BitsTransfer -Source $url -Destination $zip
            }
        }
        try {
            Expand-Archive -LiteralPath $zip -DestinationPath $cache -Force
        } catch {
            Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
            throw 'Portable compiler archive could not be extracted. Delete cpp_engine\.toolchain-cache and retry FIRST_SETUP.bat.'
        }
        $portable = Get-ChildItem -LiteralPath $cache -Filter 'clang++.exe' -Recurse | Select-Object -First 1
    }
    if (-not $portable) { throw 'Portable clang++.exe could not be located.' }
    $rc = Invoke-Compile $portable.FullName @('-std=c++20','-O3','-DNDEBUG','-static','-pthread',("-I" + $inc),$src,'-o',$out)
    if ($rc -ne 0) {
        Write-Host '[C++] Static build failed; retrying with runtime DLLs.'
        $rc = Invoke-Compile $portable.FullName @('-std=c++20','-O3','-DNDEBUG','-pthread',("-I" + $inc),$src,'-o',$out)
        if ($rc -ne 0) { throw ('C++ compilation failed with exit code ' + $rc) }
        foreach ($dll in @('libc++.dll','libunwind.dll','libssp-0.dll','libwinpthread-1.dll')) {
            $found = Get-ChildItem -LiteralPath $cache -Filter $dll -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($found) { Copy-Item -LiteralPath $found.FullName -Destination (Join-Path $bin $dll) -Force }
        }
    }
}

if (-not (Test-Path -LiteralPath $out)) { throw 'Compiler returned success but engine executable is missing.' }
$selfTest = & $out --self-test 2>&1 | Out-String
Write-Host $selfTest
if ($LASTEXITCODE -ne 0 -or -not $selfTest.Contains('cpp-native-nsga2-2.0.7')) { throw 'Native engine self-test failed.' }
if ($StageOnly) {
    Write-Host ('[C++] Staged build and self-test OK: ' + $out)
    exit 0
}
Copy-Item -LiteralPath $out -Destination $finalOut -Force
$finalSelfTest = & $finalOut --self-test 2>&1 | Out-String
Write-Host $finalSelfTest
if ($LASTEXITCODE -ne 0 -or -not $finalSelfTest.Contains('cpp-native-nsga2-2.0.7')) { throw 'Promoted native engine self-test failed.' }
Write-Host '[C++] Build, atomic staging, promotion and self-test OK.'
exit 0

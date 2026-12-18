#requires -Version 5.1
<#
.SYNOPSIS
  Build the thin native bridge that talks to Ansys StackupCalcWrapper.dll.
.DESCRIPTION
  Requires Microsoft Visual C++ Build Tools (x64). The bridge is intentionally
  tiny and has no third-party dependencies. It links no Ansys code; it loads
  the locally installed Ansys DLL at runtime.
#>
param(
    [string]$OutputPath = (Join-Path $PSScriptRoot 'bin\impedance_engine_bridge.exe')
)

$ErrorActionPreference = 'Stop'
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not (Test-Path $vswhere)) {
    throw "vswhere.exe not found. Install Visual Studio Build Tools with C++ workload."
}
$installation = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath | Select-Object -First 1
if (-not $installation) {
    throw 'No MSVC x64 build tools installation was found.'
}
$vcvars = Join-Path $installation 'VC\Auxiliary\Build\vcvars64.bat'
if (-not (Test-Path $vcvars)) { throw "vcvars64.bat not found under $installation" }

$outDir = Split-Path -Parent $OutputPath
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$obj = Join-Path $outDir ("engine_bridge-" + [guid]::NewGuid().ToString('N') + '.obj')
$src = Join-Path $PSScriptRoot 'engine_bridge.cpp'
$cmd = 'call "{0}" >nul && cl /nologo /EHsc /O2 /MT /std:c++17 /W3 /DUNICODE /D_UNICODE "{1}" /Fo"{2}" /Fe"{3}" /link /Brepro' -f $vcvars, $src, $obj, $OutputPath
try {
    & cmd.exe /d /s /c $cmd
    if ($LASTEXITCODE -ne 0) { throw "MSVC build failed with exit code $LASTEXITCODE" }
} finally {
    Remove-Item -LiteralPath $obj -Force -ErrorAction SilentlyContinue
}
Write-Host "Built $OutputPath"

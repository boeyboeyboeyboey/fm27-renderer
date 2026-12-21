$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$sdkRoot = "E:\Tools\UE_AutoSDK\HostWin64\Win64"
$vsRoot = "$sdkRoot\VS2022\14.44.35207"
$winSdkVer = "10.0.22621.0"
$winInc = "$sdkRoot\Windows Kits\10\Include\$winSdkVer"
$winLib = "$sdkRoot\Windows Kits\10\Lib\$winSdkVer"

$cl = "$vsRoot\bin\Hostx64\x64\cl.exe"
if (-not (Test-Path $cl)) {
    throw "cl.exe not found at $cl"
}

$outDir = Join-Path $scriptDir "bin"
New-Item -ItemType Directory -Path $outDir -Force | Out-Null

$env:PATH = "$vsRoot\bin\Hostx64\x64;$env:PATH"
$env:INCLUDE = "$vsRoot\include;$winInc\ucrt;$winInc\um;$winInc\shared"
$env:LIB = "$vsRoot\lib\x64;$winLib\ucrt\x64;$winLib\um\x64"

$src = Join-Path $scriptDir "FM27SharedTexD3D11.cpp"
$outDll = Join-Path $outDir "FM27SharedTexD3D11.dll"

& $cl /nologo /std:c++17 /O2 /MD /EHsc /W4 /LD $src /Fe:$outDll /Fo:"$outDir\FM27SharedTexD3D11.obj" /link /DLL d3d11.lib dxgi.lib
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Output "Built: $outDll"
Get-Item $outDll | Select-Object FullName, Length, LastWriteTime

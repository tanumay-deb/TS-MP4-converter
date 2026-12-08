<#
  Lay out the Microsoft Store (MSIX) package from the built app folder, and pack it when
  the Windows SDK's makeappx.exe is there (it is on GitHub's Windows runners).

  Usage (after .\build.ps1):
    .\packaging\msix.ps1                  # version from app.py
    .\packaging\msix.ps1 -Version 1.7.9   # CI passes the tag

  Output: dist\msix\ (the unpacked package) and dist\TSConverter-<version>.msix.
  The .msix is unsigned: the Store signs it. To try the unpacked package on a PC with
  Developer Mode on:   Add-AppxPackage -Register dist\msix\AppxManifest.xml
  and to remove it:     Get-AppxPackage Tanumaydeb.TS-Converter | Remove-AppxPackage
#>
param([string]$Version)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)        # the repo root

if (-not $Version) {
    $Version = (Select-String app.py -Pattern '^APP_VERSION = "(.+)"').Matches[0].Groups[1].Value
}
$app = "dist\TSConverter"
if (-not (Test-Path "$app\TSConverter.exe")) { throw "build the app first (.\build.ps1)" }

$layout = "dist\msix"
Remove-Item -Recurse -Force $layout -ErrorAction SilentlyContinue
Copy-Item -Recurse $app $layout
New-Item -ItemType Directory -Force "$layout\Assets" | Out-Null
@'
import sys
from PIL import Image
icon = Image.open("assets/icon.png").convert("RGBA")
sizes = {"StoreLogo": 50, "Square44x44Logo": 44, "Square150x150Logo": 150}
# Sharp taskbar and Start menu icons at each size, without a tile plate behind them.
sizes.update({f"Square44x44Logo.targetsize-{s}_altform-unplated": s for s in (16, 24, 32, 48, 256)})
for name, s in sizes.items():
    icon.resize((s, s), Image.LANCZOS).save(f"{sys.argv[1]}/{name}.png")
'@ | python - "$layout\Assets"
if ($LASTEXITCODE -ne 0) { throw "making the Store logos failed" }

# MSIX versions have four parts, and the Store wants the last one to be 0.
(Get-Content packaging\AppxManifest.xml -Raw).Replace('$VERSION$', "$Version.0") |
    Set-Content "$layout\AppxManifest.xml" -NoNewline -Encoding utf8

$makeappx = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\makeappx.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName | Select-Object -Last 1
if (-not $makeappx) {
    Write-Warning "makeappx.exe not found (Windows SDK): the unpacked package is in $layout"
    return
}
$msix = "dist\TSConverter-$Version.msix"
& $makeappx.FullName pack /o /d $layout /p $msix
if ($LASTEXITCODE -ne 0) { throw "makeappx pack failed" }
Write-Host "==> $msix" -ForegroundColor Green

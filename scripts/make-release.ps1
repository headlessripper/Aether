<#
.SYNOPSIS
  Builds the files for an Aether release on GitHub, in the format the built-in updater reads
  (crates/aether-core/src/update.rs):

    dist\Aether-<version>-win-x64.zip          aether-core.exe, aether-studio.exe, voice\ (code only)
    dist\Aether-<version>-win-x64.zip.sha256   its SHA-256

.EXAMPLE
  .\scripts\make-release.ps1 -Version 0.2.0
  Sets the version everywhere, builds, and packs. Then publish the release:
    gh release create v0.2.0 dist\Aether-0.2.0-win-x64.zip dist\Aether-0.2.0-win-x64.zip.sha256 --title "Aether 0.2.0" --notes-file notes.md

  Installed copies of Aether find it within a day (or at once with Studio > About > Check now).
  The Python environment and the models are not in the zip; they stay as installed.
#>
param(
  [Parameter(Mandatory)][ValidatePattern('^\d+\.\d+\.\d+$')][string]$Version,
  [switch]$NoBuild
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Set-Version([string]$path, [string]$pattern, [string]$replacement) {
  $text = [IO.File]::ReadAllText($path)
  $new = [regex]::Replace($text, $pattern, $replacement, 'Multiline')
  if ($new -ne $text) { [IO.File]::WriteAllText($path, $new, (New-Object Text.UTF8Encoding $false)) }
}
# One version for the core, Studio and the installer to compare.
Set-Version "$root\Cargo.toml" '(?<=^\[workspace\.package\][\s\S]*?^version = ")[^"]+' $Version
Set-Version "$root\studio\package.json" '(?<="version": ")[^"]+' $Version
Set-Version "$root\studio\src-tauri\tauri.conf.json" '(?<="version": ")[^"]+' $Version
if (Test-Path "$root\studio\src-tauri\Cargo.toml") {
  Set-Version "$root\studio\src-tauri\Cargo.toml" '(?<=^version = ")[^"]+' $Version
}

if (-not $NoBuild) {
  Push-Location studio; npm run build; if ($LASTEXITCODE) { throw "studio build failed" }; Pop-Location
  cargo build --release -p aether-core; if ($LASTEXITCODE) { throw "core build failed" }
  cargo build --release -p aether-studio; if ($LASTEXITCODE) { throw "studio build failed" }
  cargo test --release -p aether-core; if ($LASTEXITCODE) { throw "core tests failed" }
}

$name = "Aether-$Version-win-x64"
$stage = "$root\dist\$name"
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item "$root\target\release\aether-core.exe", "$root\target\release\aether-studio.exe" $stage

# The voice code, without the environment, caches, tests or benchmarks.
$voice = "$root\voice"
Get-ChildItem $voice -Recurse -File | Where-Object {
  $rel = $_.FullName.Substring($voice.Length + 1)
  $rel -notmatch '^(\.venv|bench)\\' -and $rel -notmatch '(^|\\)__pycache__\\' -and $_.Name -notlike 'test_*.py' -and $_.Extension -ne '.pyc'
} | ForEach-Object {
  $dest = Join-Path "$stage\voice" $_.FullName.Substring($voice.Length + 1)
  New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
  Copy-Item $_.FullName $dest
}
foreach ($f in 'LICENSE', 'README.md') { if (Test-Path "$root\$f") { Copy-Item "$root\$f" $stage } }

$zip = "$root\dist\$name.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "$stage\*" -DestinationPath $zip -CompressionLevel Optimal
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$zip.sha256", "$hash  $name.zip`n")
$size = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "`n$zip ($size MB)`nsha256 $hash"
Write-Host "Publish: gh release create v$Version `"$zip`" `"$zip.sha256`" --title `"Aether $Version`" --notes-file notes.md"

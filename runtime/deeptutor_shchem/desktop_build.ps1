param(
    [string]$Python = "python",
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')]
    [string]$BuildTag,
    [switch]$OneFile,
    [string]$OutputRoot
)
$ErrorActionPreference = "Stop"
$RuntimeRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkspaceRoot = (Resolve-Path (Join-Path $RuntimeRoot "..\..")).Path
$EntryPoint = Join-Path $RuntimeRoot "desktop_teacher_workbench.pyw"

function Get-WorkbenchSourceCommit {
    # Source archives without Git remain buildable, but cannot claim a verified commit.
    if (-not (Test-Path -LiteralPath (Join-Path $WorkspaceRoot ".git"))) { return }
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { return }
    $Revision = git -C $WorkspaceRoot rev-parse --verify HEAD
    if ($LASTEXITCODE -ne 0 -or $Revision -notmatch '^[a-fA-F0-9]{40}$') { return }
    $Changes = git -C $WorkspaceRoot status --porcelain --untracked-files=normal -- integrations knowledge runtime/deeptutor_shchem/desktop_teacher_workbench.pyw runtime/deeptutor_shchem/desktop_build.ps1 runtime/deeptutor_shchem/package_resources.py
    if ($LASTEXITCODE -eq 0 -and -not $Changes) { return $Revision }
}

$SourceCommit = Get-WorkbenchSourceCommit
$BuildRoot = $RuntimeRoot
if ($OutputRoot) {
    if (-not ($OutputRoot -match '^[A-Za-z]:[\\/]' -or $OutputRoot -match '^[\\/]{2}[^\\/]+[\\/][^\\/]+')) {
        throw "OutputRoot must be an absolute directory path."
    }
    $BuildRoot = [IO.Path]::GetFullPath($OutputRoot)
    if (Test-Path -LiteralPath $BuildRoot -PathType Leaf) {
        throw "OutputRoot must be a directory, not an existing file."
    }
}
$DistRoot = Join-Path $BuildRoot "desktop_dist"
$WorkRoot = Join-Path $BuildRoot "desktop_build"
$SpecRoot = Join-Path $BuildRoot "desktop_spec"
if ($BuildTag) {
    $DistRoot = Join-Path $BuildRoot "desktop_dist_$BuildTag"
    $WorkRoot = Join-Path $BuildRoot "desktop_build_$BuildTag"
    $SpecRoot = Join-Path $BuildRoot "desktop_spec_$BuildTag"
}
foreach ($BuildOutputPath in @($DistRoot, $WorkRoot, $SpecRoot)) {
    if (Test-Path -LiteralPath $BuildOutputPath) {
        throw "Build output already exists. Choose a fresh -BuildTag; existing files were not changed."
    }
}
$OriginalSearchPath = $env:Path
$BuildSearchPathEntries = @(
    $OriginalSearchPath -split [IO.Path]::PathSeparator |
        Where-Object {
            $entry = $_.Trim()
            $entry -and $entry -notmatch '(?i)[\\/]\.cache[\\/]codex-runtimes[\\/].*[\\/]dependencies[\\/]native([\\/]|$)'
        }
)
try {
    $env:Path = [string]::Join([IO.Path]::PathSeparator, $BuildSearchPathEntries)
    & $Python -c "import PySide6, PyInstaller, jsonschema, PIL, docx, pptx, pypdf, pypdfium2; from PySide6 import QtPdf, QtPdfWidgets"
    if ($LASTEXITCODE -ne 0) { throw "Desktop build dependencies are unavailable." }
    $ResourceScript = Join-Path $RuntimeRoot "package_resources.py"
    $ResourceJson = & $Python $ResourceScript --arguments
    if ($LASTEXITCODE -ne 0) { throw "Declared software resources are incomplete." }
    $ResourceArguments = @($ResourceJson | ConvertFrom-Json)
    $Arguments = @(
        "-m", "PyInstaller", "--windowed", "--noupx",
        "--name", "沪上化学智研台", "--paths", $WorkspaceRoot,
        "--distpath", $DistRoot, "--workpath", $WorkRoot, "--specpath", $SpecRoot,
        "--hidden-import", "PySide6.QtSvg",
        "--hidden-import", "PySide6.QtPdf",
        "--hidden-import", "PySide6.QtPdfWidgets",
        "--hidden-import", "pypdfium2",
        "--exclude-module", "integrations.deeptutor_shchem_v1.service",
        "--exclude-module", "integrations.deeptutor_shchem_v1.http_app",
        "--exclude-module", "integrations.deeptutor_shchem_v1.launcher",
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets"
    )
    $Arguments += $ResourceArguments
    if ($OneFile) { $Arguments += "--onefile" }
    $Arguments += $EntryPoint
    & $Python @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Desktop build failed." }
}
finally { $env:Path = $OriginalSearchPath }
if (-not $OneFile) {
    $InternalRoot = Join-Path $DistRoot "沪上化学智研台\_internal"
    $UnexpectedIcu = @(
        Get-ChildItem -LiteralPath $InternalRoot -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -eq "icuuc.dll" -or $_.Name -like "icudt*.dll" }
    )
    if ($UnexpectedIcu.Count -gt 0) { throw "Unexpected external ICU DLL in package." }
    if ($SourceCommit -and $SourceCommit -eq (Get-WorkbenchSourceCommit)) {
        $Executable = Join-Path $DistRoot "沪上化学智研台\沪上化学智研台.exe"
        $Stamp = [ordered]@{
            source_commit = $SourceCommit
            executable_sha256 = (Get-FileHash -LiteralPath $Executable -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        $Stamp | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $InternalRoot "workbench-source.json") -Encoding ASCII
    } else {
        Write-Warning "Cannot attest a clean source revision. This build remains available for development."
    }
}
Write-Host "Build completed: $DistRoot"

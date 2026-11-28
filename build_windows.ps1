# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

# Windows build script for Revolution EDA
# Builds a standalone binary using a Poetry virtual environment.
# Most Nuitka options come from nuitka-project directives in reveda.py;
# this script only adds platform-specific flags.
#
# Usage:
#   .\build_windows.ps1                          # default: Python 3.14 + zip
#   .\build_windows.ps1 -PythonVersions 3.13,3.14
#   .\build_windows.ps1 -VenvDir C:\path\to\venv # explicit Poetry venv
#   .\build_windows.ps1 -SkipZip                 # dist folder only (for Inno Setup)

param(
    [string[]]$PythonVersions = @("3.14"),
    [string]$VenvDir = $env:POETRY_VENV,
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"

$ScriptDir = $PSScriptRoot
$ProjectName = "reveda"
$EntryPoint = Join-Path $ScriptDir "reveda.py"

# Pinned for reproducible builds; bump deliberately. Keep in sync with the
# nuitka constraint in pyproject.toml. 4.3.x is safe only because reveda.py
# carries --experimental=disable-freelist-all (see AGENTS.md).
$NuitkaVersion = "4.3.5"

$VenvBase = if ($env:POETRY_VENV_BASE) { $env:POETRY_VENV_BASE } else { "C:\Users\eskiye50\poetryenvs" }
$BuiltCount = 0
$OutputBase = "C:\Users\eskiye50\dist"
$Jobs = if ($env:NUITKA_JOBS) { [int]$env:NUITKA_JOBS } else { [Environment]::ProcessorCount }

if ($VenvDir -and $PythonVersions.Count -gt 1) {
    throw "-VenvDir/POETRY_VENV points at a single interpreter; build one " +
        "Python version at a time or drop -VenvDir so envs are auto-detected."
}

function Assert-NoBundledLicense {
    param(
        [string]$ReportPath,
        [string]$DistPath
    )

    [xml]$Report = Get-Content -LiteralPath $ReportPath -Raw
    if ($Report.DocumentElement.Name -ne "nuitka-compilation-report") {
        throw "Unexpected Nuitka report format: $ReportPath"
    }
    $LicenseModules = @($Report.SelectNodes("/nuitka-compilation-report/module") |
        Where-Object { $_.name -eq "revedaLicense" -or $_.name -like "revedaLicense.*" })
    if ($LicenseModules.Count -gt 0) {
        throw "Private license module included in Nuitka report: $($LicenseModules.name -join ', ')"
    }
    $LicenseFiles = @(Get-ChildItem -LiteralPath $DistPath -Recurse -Force |
        Where-Object { $_.Name -eq "revedaLicense" -or $_.Name -like "revedaLicense.*" })
    if ($LicenseFiles.Count -gt 0) {
        throw "Private license module found in build output: $($LicenseFiles.FullName -join ', ')"
    }
}

foreach ($PyVer in $PythonVersions) {
    $ArtifactName = "windows-amd64-py${PyVer}"
    Write-Host "========================================" -ForegroundColor Cyan
    Write-Host "Building Revolution EDA for Windows with Python $PyVer" -ForegroundColor Cyan
    Write-Host "========================================" -ForegroundColor Cyan

    # Find Poetry virtual environment
    if ($VenvDir) {
        $MatchedDirs = @(Get-Item -LiteralPath $VenvDir -ErrorAction SilentlyContinue)
    } else {
        $Pattern = Join-Path $VenvBase "*py$PyVer"
        $MatchedDirs = Get-ChildItem -Directory -Path $Pattern -ErrorAction SilentlyContinue |
            Sort-Object Name
    }

    if (-not $MatchedDirs) {
        $Where = if ($VenvDir) { $VenvDir } else { $Pattern }
        Write-Warning "Poetry env for Python $PyVer not found at $Where -- skipping"
        continue
    }
    if ($MatchedDirs.Count -gt 1) {
        throw "Multiple Poetry envs match Python ${PyVer}: " +
            "$($MatchedDirs.FullName -join '; '). " +
            "Pass -VenvDir or set POETRY_VENV to select one."
    }

    $PythonPath = Join-Path $MatchedDirs[0].FullName "Scripts\python.exe"
    if (-not (Test-Path $PythonPath)) {
        Write-Warning "python.exe not found in $($MatchedDirs[0].FullName) -- skipping"
        continue
    }

    # Verify the interpreter actually is the requested version; a wrong env
    # would silently produce a mislabeled artifact.
    $VenvPyVer = (& $PythonPath -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
    if ($LASTEXITCODE -ne 0 -or "$VenvPyVer".Trim() -ne $PyVer) {
        throw "$PythonPath reports version '$VenvPyVer', expected $PyVer -- " +
            "refusing to build a mislabeled artifact."
    }

    Write-Host "Using Python: $PythonPath"

    # Ensure a pinned nuitka is installed
    Write-Host "Installing build dependencies (nuitka==$NuitkaVersion)..."
    & $PythonPath -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip self-upgrade failed for $PythonPath" }
    & $PythonPath -m pip install "nuitka==$NuitkaVersion"
    if ($LASTEXITCODE -ne 0) { throw "Failed to install nuitka==$NuitkaVersion" }

    # Output directory per Python version
    $OutputDir = Join-Path $OutputBase "revolution-eda\$ArtifactName"
    if (Test-Path $OutputDir) {
        Write-Host "Cleaning previous build..."
        Remove-Item -Recurse -Force $OutputDir
    }
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

    # Build with Nuitka (most options come from nuitka-project directives in reveda.py)
    # Only specify overrides and platform-specific flags here
    Write-Host "Building with Nuitka $NuitkaVersion (this may take 10-30 minutes)..."
    $BuildReport = Join-Path $OutputDir "nuitka-report.xml"
    & $PythonPath -m nuitka `
        --msvc=latest `
        --output-dir=$OutputDir `
        --report=$BuildReport `
        --assume-yes-for-downloads `
        --jobs=$Jobs `
        --lto=no `
        $EntryPoint

    if ($LASTEXITCODE -ne 0) {
        throw "Nuitka build failed for Python $PyVer"
    }

    # Move .dist contents to final location
    $DistFolder = Join-Path $OutputDir "$ProjectName.dist"
    $FinalFolder = Join-Path $OutputDir $ProjectName
    if (-not (Test-Path $DistFolder)) {
        throw "Expected Nuitka output $DistFolder was not produced " +
            "(is --standalone still configured in reveda.py?)"
    }
    Write-Host "Organizing build output..."
    Rename-Item -Path $DistFolder -NewName $ProjectName

    # Ensure defaultPDK runtime data exists on disk next to the executable.
    # The PDK code itself is embedded via --include-package=defaultPDK in
    # reveda.py, but layer stipple textures and config.json are looked up
    # through filesystem paths relative to the package/REVEDA_PDK_PATH.
    $PdkSrc = Join-Path $ScriptDir "defaultPDK"
    $PdkDst = Join-Path $FinalFolder "defaultPDK"
    foreach ($Item in @("config.json", "stipples")) {
        $Src = Join-Path $PdkSrc $Item
        $Dst = Join-Path $PdkDst $Item
        if ((Test-Path $Src) -and -not (Test-Path $Dst)) {
            New-Item -ItemType Directory -Force -Path $PdkDst | Out-Null
            Copy-Item -Path $Src -Destination $Dst -Recurse -Force
        }
    }

    # Copy .env.example for reference
    $EnvExample = Join-Path $ScriptDir ".env.example"
    if (Test-Path $EnvExample) {
        Copy-Item $EnvExample -Destination $FinalFolder -Force
    }

    Assert-NoBundledLicense -ReportPath $BuildReport -DistPath $FinalFolder

    # Clean up build artifacts
    Write-Host "Cleaning up build artifacts..."
    $BuildFolder = Join-Path $OutputDir "$ProjectName.build"
    if (Test-Path $BuildFolder) { Remove-Item -Recurse -Force $BuildFolder }

    if (-not $SkipZip) {
        # Create zip artifact
        Write-Host "Creating zip artifact..."
        $ZipName = Join-Path $OutputBase "revolution-eda\${ArtifactName}.zip"
        Compress-Archive -Path $FinalFolder -DestinationPath $ZipName -Force
        Write-Host "Build completed! Artifact: $ZipName" -ForegroundColor Green
    } else {
        Write-Host "Build completed! Dist folder: $FinalFolder" -ForegroundColor Green
    }
    $BuiltCount++
    Write-Host ""
}

if ($BuiltCount -eq 0) {
    Write-Warning "No builds were produced."
} else {
    Write-Host "All builds completed ($BuiltCount of $($PythonVersions.Count))." -ForegroundColor Green
}

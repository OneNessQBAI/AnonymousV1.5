<#
.SYNOPSIS
    Install every dependency of Anonymous V1.5 and launch it.

.DESCRIPTION
    One command that takes a bare machine to a running platform:

      1. Docker Desktop       (container runtime)
      2. Python 3.11+         (the API and the test-suite)
      3. Ollama               (the local model server)
      4. the model itself     (pulled once, cached on the host)
      5. the container image  (Kali, the tool corpus and the PWA)

    The script is idempotent: anything already installed is left alone.
    Use -SkipImage to launch an image that has already been built.

.EXAMPLE
    .\scripts\install.ps1
    .\scripts\install.ps1 -SkipImage -NoBrowser
#>
[CmdletBinding()]
param(
    [switch]$SkipImage,
    [switch]$NoBrowser,
    [switch]$SkipModel,
    [string]$Model = "hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Message)
    Write-Host "    [ok] $Message" -ForegroundColor Green
}

function Write-Skip {
    param([string]$Message)
    Write-Host "    [skip] $Message" -ForegroundColor DarkGray
}

function Write-Fail {
    param([string]$Message)
    Write-Host "    [fail] $Message" -ForegroundColor Red
}

function Test-Command {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Get-PythonVersion {
    <#
        Return the version of a real Python, or $null.

        Windows ships a "python" alias in the WindowsApps folder that opens
        the Microsoft Store instead of running an interpreter, so a candidate
        is only accepted when it actually reports a version.
    #>
    param([string]$Candidate)

    $path = (Get-Command $Candidate -ErrorAction SilentlyContinue).Source
    if (-not $path) { return $null }
    if ($path -like "*WindowsApps*") { return $null }

    $version = & $Candidate -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
    if (-not $version) { return $null }
    return $version
}

function Invoke-Winget {
    param([string]$Id, [string]$Name)

    if (-not (Test-Command "winget")) {
        Write-Fail "winget is not available, so $Name cannot be installed automatically."
        return $false
    }

    Write-Host "    installing $Name via winget..." -ForegroundColor Yellow
    & winget install --id $Id --exact --silent `
        --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Null

    if ($LASTEXITCODE -ne 0) {
        Write-Fail "winget could not install $Name (exit $LASTEXITCODE)."
        return $false
    }
    Write-Ok "$Name installed"
    return $true
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($machine) { $env:Path = "$machine;$env:Path" }
    if ($user) { $env:Path = "$env:Path;$user" }
}

# -- Docker ---------------------------------------------------------------

function Install-Docker {
    Write-Step "Docker"

    if (Test-Command "docker") {
        Write-Ok "docker is installed"
    } else {
        if (-not (Invoke-Winget -Id "Docker.DockerDesktop" -Name "Docker Desktop")) {
            throw "Docker is required."
        }
        Refresh-Path
    }

    if (-not (Test-Command "docker")) {
        throw "docker is still not on PATH after the installation. Restart the terminal and run this script again."
    }

    # The daemon has to be running before the image can be built.
    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Write-Host "    waiting for the Docker daemon..." -ForegroundColor DarkGray
        Start-Sleep -Seconds 4
    }
    if (-not $ready) {
        throw "The Docker daemon is not responding. Start Docker Desktop and run this script again."
    }
    Write-Ok "the Docker daemon is running"
}

# -- Python ---------------------------------------------------------------

function Install-Python {
    Write-Step "Python"

    $python = $null
    foreach ($candidate in @("python3", "python")) {
        $version = Get-PythonVersion -Candidate $candidate
        if ($version -and [version]$version -ge [version]"3.11") {
            $python = $candidate
            Write-Ok "python $version ($candidate)"
            break
        }
    }

    if (-not $python) {
        if (-not (Invoke-Winget -Id "Python.Python.3.12" -Name "Python 3.12")) {
            throw "Python 3.11 or newer is required."
        }
        Refresh-Path
        $python = "python"
        $version = Get-PythonVersion -Candidate $python
        if (-not $version) {
            throw "Python was installed but is not on PATH. Restart the terminal and run this script again."
        }
        Write-Ok "python $version ($python)"
    }

    # The virtual environment holds the platform's own dependencies.
    $venv = Join-Path $RepoRoot ".venv"
    if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) {
        Write-Host "    creating the virtual environment..." -ForegroundColor Yellow
        & $python -m venv $venv
    }
    $venvPython = Join-Path $venv "Scripts\python.exe"

    Write-Host "    installing the Python dependencies..." -ForegroundColor Yellow
    & $venvPython -m pip install --quiet --upgrade pip
    & $venvPython -m pip install --quiet -r (Join-Path $RepoRoot "requirements-dev.txt")
    if ($LASTEXITCODE -ne 0) { throw "The Python dependencies failed to install." }
    Write-Ok "the Python dependencies are installed"
    return $venvPython
}

# -- Ollama ---------------------------------------------------------------

function Install-Ollama {
    Write-Step "Ollama"

    if (-not (Test-Command "ollama")) {
        if (-not (Invoke-Winget -Id "Ollama.Ollama" -Name "Ollama")) {
            throw "Ollama is required."
        }
        Refresh-Path
    }
    if (-not (Test-Command "ollama")) {
        throw "ollama is still not on PATH. Restart the terminal and run this script again."
    }
    Write-Ok "ollama $((& ollama --version 2>$null | Select-Object -Last 1))"

    # The server runs as a desktop app on Windows; it is started on demand.
    $env:OLLAMA_HOST = "127.0.0.1:11434"
    $up = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        try {
            Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3 | Out-Null
            $up = $true
            break
        } catch {
            Start-Sleep -Seconds 2
        }
    }
    if (-not $up) {
        Write-Host "    starting the Ollama server..." -ForegroundColor Yellow
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden | Out-Null
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            try {
                Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3 | Out-Null
                $up = $true
                break
            } catch {
                Start-Sleep -Seconds 2
            }
        }
    }
    if (-not $up) { throw "The Ollama server did not come up on 127.0.0.1:11434." }
    Write-Ok "the Ollama server is running"

    if ($SkipModel) {
        Write-Skip "skipping the model download"
        return
    }

    $present = (Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 10).models.name
    if ($present -contains $Model) {
        Write-Ok "the model is already present: $Model"
        return
    }

    Write-Host "    pulling $Model (about 400 MB, once)..." -ForegroundColor Yellow
    & ollama pull $Model
    if ($LASTEXITCODE -ne 0) { throw "The model could not be pulled." }
    Write-Ok "the model is ready"
}

# -- image and launch -----------------------------------------------------

function Build-Image {
    Write-Step "The container image"
    if ($SkipImage) {
        Write-Skip "skipping the image build"
        return
    }
    Write-Host "    building anonymous-v15 (the tool corpus takes a while)..." -ForegroundColor Yellow
    Push-Location $RepoRoot
    try {
        & docker build -f docker/Dockerfile -t anonymous-v15:latest --build-arg INSTALL_WORDLISTS=0 .
        if ($LASTEXITCODE -ne 0) { throw "The image build failed." }
    } finally {
        Pop-Location
    }
    Write-Ok "the image is built"
}

function Start-Platform {
    Write-Step "Starting the platform"

    Push-Location $RepoRoot
    try {
        & docker compose up -d
        if ($LASTEXITCODE -ne 0) { throw "docker compose up failed." }

        Write-Host "    waiting for the API to become healthy..." -ForegroundColor Yellow
        $healthy = $false
        for ($attempt = 0; $attempt -lt 60; $attempt++) {
            try {
                $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 4
                if ($health.status -eq "ok") { $healthy = $true; break }
            } catch {
                Start-Sleep -Seconds 3
            }
        }
        if (-not $healthy) {
            Write-Host "    the API did not become healthy; the container log follows" -ForegroundColor Yellow
            & docker compose logs --tail 40
            throw "The platform did not start."
        }
    } finally {
        Pop-Location
    }

    $status = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/status" -TimeoutSec 10
    Write-Ok "the API is healthy on port $Port"
    Write-Host "    tools: $($status.tools)   agents: $($status.agents.Count)   model: $($status.model)" -ForegroundColor DarkGray

    $url = "http://127.0.0.1:$Port/"
    Write-Host ""
    Write-Host "    the console is at $url" -ForegroundColor Green
    Write-Host "    the API docs are at http://127.0.0.1:$Port/docs" -ForegroundColor DarkGray

    if (-not $NoBrowser) {
        Start-Process $url
        Write-Ok "the browser is open"
    }
}

# -- run ------------------------------------------------------------------

try {
    Write-Host ""
    Write-Host "Anonymous V1.5 - installing and launching" -ForegroundColor White
    Write-Host "repository: $RepoRoot" -ForegroundColor DarkGray

    Install-Docker
    Install-Python | Out-Null
    Install-Ollama
    Build-Image
    Start-Platform

    Write-Host ""
    Write-Host "Done. The platform is running." -ForegroundColor Green
    Write-Host "Stop it with: docker compose down" -ForegroundColor DarkGray
    exit 0
} catch {
    Write-Host ""
    Write-Host "Installation failed: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

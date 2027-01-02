#requires -Version 5.1
<#
.SYNOPSIS
Run the pytest suite against a throwaway local PostgreSQL server.

.DESCRIPTION
Downloads the pinned PostgreSQL 16.9 portable Windows binaries into a temporary
directory, verifies the archive SHA-256, initialises a fresh cluster, starts it
on the requested local port, runs pytest with KPF_TEST_DATABASE_URL pointing at
the empty "kpf" database, then stops the server and removes the temporary
directory (unless -Keep is set). Nothing is installed system-wide.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [int]$Port = 5433,
    [string]$TestPath = "tests",
    [switch]$Keep
)

$ErrorActionPreference = "Stop"

$PgVersion = "16.9-1"
$PgUrl = "https://get.enterprisedb.com/postgresql/postgresql-$PgVersion-windows-x64-binaries.zip"
$PgSha256 = "304eb7dab70717015c4fd09986122e470d53a57a3a2b443d31e2c1d83d88db88"

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "This helper downloads Windows PostgreSQL binaries. On Linux/macOS run PostgreSQL yourself and set KPF_TEST_DATABASE_URL."
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $candidates = @()
    if ($env:VIRTUAL_ENV) {
        $candidates += (Join-Path $env:VIRTUAL_ENV "Scripts\python.exe")
    }
    $candidates += (Join-Path $RepoRoot ".venv\Scripts\python.exe")
    $candidates += (Join-Path $RepoRoot "venv\Scripts\python.exe")
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            $Python = $candidate
            break
        }
    }
    if (-not $Python) {
        $Python = "python"
    }
}

& $Python --version *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Python interpreter not found: $Python. Pass -Python with the project's interpreter."
}

$WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("kpf-pg-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
$ZipPath = Join-Path $WorkDir "postgresql-$PgVersion.zip"
$BinDir = Join-Path $WorkDir "pgsql\bin"
$DataDir = Join-Path $WorkDir "pgdata"
$PgLog = Join-Path $WorkDir "postgres.log"
$PgCtl = Join-Path $BinDir "pg_ctl.exe"
$InitDb = Join-Path $BinDir "initdb.exe"
$Createdb = Join-Path $BinDir "createdb.exe"
$PgIsReady = Join-Path $BinDir "pg_isready.exe"

$PreviousDatabaseUrl = $env:KPF_TEST_DATABASE_URL
$PreviousPath = $env:PATH
$ServerStarted = $false
$ExitCode = 1

New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
try {
    Write-Host "Downloading PostgreSQL $PgVersion portable binaries..."
    if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
        & curl.exe -s -L --fail -o $ZipPath $PgUrl
        if ($LASTEXITCODE -ne 0) {
            throw "Download failed: $PgUrl"
        }
    }
    else {
        $ProgressPreference = "SilentlyContinue"
        Invoke-WebRequest -Uri $PgUrl -OutFile $ZipPath -UseBasicParsing
    }

    $ActualSha256 = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ActualSha256 -ne $PgSha256) {
        throw "SHA-256 mismatch for $PgUrl (expected $PgSha256, got $ActualSha256)."
    }

    Write-Host "Extracting archive..."
    if (Get-Command tar.exe -ErrorAction SilentlyContinue) {
        & tar.exe -xf $ZipPath -C $WorkDir
        if ($LASTEXITCODE -ne 0) {
            throw "Archive extraction failed."
        }
    }
    else {
        Expand-Archive -Path $ZipPath -DestinationPath $WorkDir -Force
    }

    Write-Host "Initialising temporary cluster..."
    & $InitDb -D $DataDir -U postgres -A trust -E UTF8 --locale=C *> (Join-Path $WorkDir "initdb.log")
    if ($LASTEXITCODE -ne 0) {
        throw "initdb failed. See $(Join-Path $WorkDir 'initdb.log')."
    }

    & $PgIsReady -h localhost -p $Port -U postgres *> $null
    if ($LASTEXITCODE -eq 0) {
        throw "Port $Port is already in use. Pass -Port with a free port."
    }

    Write-Host "Starting PostgreSQL on port $Port..."
    # Do not use -Wait here: it would also wait for the background postgres server
    # that pg_ctl spawns. Poll pg_isready instead, which is what startup needs.
    $StartArgs = "-D `"$DataDir`" -l `"$PgLog`" -o `"-p $Port -c listen_addresses=localhost`" start"
    $StartProc = Start-Process -FilePath $PgCtl -ArgumentList $StartArgs -WindowStyle Hidden -PassThru
    $ServerStarted = $true

    $Ready = $false
    for ($Attempt = 0; $Attempt -lt 60; $Attempt++) {
        $StartProc.Refresh()
        if ($StartProc.HasExited -and $StartProc.ExitCode -ne 0) {
            $logText = if (Test-Path -LiteralPath $PgLog) { Get-Content -LiteralPath $PgLog -Raw } else { "" }
            throw "pg_ctl start failed with exit code $($StartProc.ExitCode). $logText"
        }
        & $PgIsReady -h localhost -p $Port -U postgres *> $null
        if ($LASTEXITCODE -eq 0) {
            $Ready = $true
            break
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $Ready) {
        $logText = if (Test-Path -LiteralPath $PgLog) { Get-Content -LiteralPath $PgLog -Raw } else { "" }
        throw "PostgreSQL did not become ready. $logText"
    }

    & $Createdb -h localhost -p $Port -U postgres kpf *> (Join-Path $WorkDir "createdb.log")
    if ($LASTEXITCODE -ne 0) {
        throw "createdb failed. See $(Join-Path $WorkDir 'createdb.log')."
    }

    $env:KPF_TEST_DATABASE_URL = "postgresql://postgres:postgres@localhost:$Port/kpf"
    # Expose pg_dump/pg_restore from the portable bundle to backup/restore tests.
    $env:PATH = "$BinDir;$env:PATH"
    Write-Host "Running pytest against $env:KPF_TEST_DATABASE_URL..."
    Push-Location $RepoRoot
    try {
        & $Python -m pytest -q $TestPath
        $ExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
}
finally {
    if ($ServerStarted) {
        & $PgCtl -D $DataDir -m fast stop *> (Join-Path $WorkDir "pg_ctl_stop.log")
    }
    if ($null -ne $PreviousDatabaseUrl) {
        $env:KPF_TEST_DATABASE_URL = $PreviousDatabaseUrl
    }
    else {
        Remove-Item Env:KPF_TEST_DATABASE_URL -ErrorAction SilentlyContinue
    }
    if ($null -ne $PreviousPath) {
        $env:PATH = $PreviousPath
    }
    if ($Keep) {
        Write-Host "Temporary directory kept at $WorkDir"
    }
    else {
        Remove-Item -Recurse -Force $WorkDir -ErrorAction SilentlyContinue
    }
}

exit $ExitCode

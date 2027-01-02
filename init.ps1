# Prepares a checkout of MAGI: creates .env with random secrets. Starts nothing.
# An existing .env is never changed. deploy\install.ps1 uses this for the same step.
# Options: --quiet (do not print the next steps), --help.

$ErrorActionPreference = 'Stop'

function Stop-Init([string]$Message) {
    [Console]::Error.WriteLine("error: $Message")
    exit 1
}

$quiet = $false
foreach ($argument in $args) {
    $option = ([string]$argument).TrimStart('-').ToLowerInvariant()
    if ($option -eq 'quiet') { $quiet = $true }
    elseif ($option -eq 'help' -or $option -eq 'h') {
        Write-Host 'Usage: powershell -ExecutionPolicy Bypass -File init.ps1 [--quiet] [--help]'
        exit 0
    }
    else { Stop-Init "unknown option: $argument (see --help)" }
}

# Runs a program silently and says whether it succeeded.
function Test-Native([string]$Program, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    & $Program @Arguments 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function New-RandomHex([int]$Bytes) {
    $buffer = New-Object byte[] $Bytes
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($buffer) } finally { $generator.Dispose() }
    return [BitConverter]::ToString($buffer).Replace('-', '').ToLowerInvariant()
}

$envFile = Join-Path $PSScriptRoot '.env'
$example = Join-Path $PSScriptRoot 'env.example'

try {
    if (Test-Path -LiteralPath $envFile) {
        if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) { Stop-Init '.env exists and is not a file' }
        Write-Host '.env already exists: kept as it is.'
        if (Select-String -LiteralPath $envFile -Pattern '^(POSTGRES_PASSWORD=(CHANGE_ME)?|MAGI_SECRET_KEY=)\s*$' -CaseSensitive -Quiet) {
            Stop-Init 'set POSTGRES_PASSWORD and MAGI_SECRET_KEY in .env first'
        }
    }
    else {
        if (-not (Test-Path -LiteralPath $example)) { Stop-Init 'env.example is missing: run this from a complete checkout' }
        foreach ($engine in @('docker', 'podman')) {
            if ((Get-Command $engine -ErrorAction SilentlyContinue) -and
                (Test-Native $engine @('volume', 'inspect', 'magi_magi-db'))) {
                Stop-Init 'a MAGI database volume exists but .env does not. Restore the previous .env: new secrets cannot open the old data.'
            }
        }
        $dbPassword = New-RandomHex 24
        $secretKey = New-RandomHex 48
        $text = New-Object System.Text.StringBuilder
        foreach ($line in [IO.File]::ReadAllLines($example)) {
            if ($line.StartsWith('POSTGRES_PASSWORD=')) { $line = "POSTGRES_PASSWORD=$dbPassword" }
            elseif ($line.StartsWith('DATABASE_URL=')) { $line = $line.Replace('CHANGE_ME', $dbPassword) }
            elseif ($line -eq 'MAGI_SECRET_KEY=') { $line = "MAGI_SECRET_KEY=$secretKey" }
            [void]$text.Append($line).Append("`n")
        }
        $temporary = "$envFile.tmp"
        try {
            [IO.File]::WriteAllText($temporary, $text.ToString(), (New-Object System.Text.UTF8Encoding($false)))
            [IO.File]::Move($temporary, $envFile)
        }
        finally {
            if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
        }
        Write-Host '.env created with new random secrets. Keep a copy somewhere safe.'
        Write-Host '.env holds secrets and inherits the permissions of its folder.'
    }

    if (-not $quiet) {
        $port = '8080'
        foreach ($line in [IO.File]::ReadAllLines($envFile)) {
            if ($line -cmatch '^MAGI_WEB_PORT=(.+)$') { $port = $Matches[1].Trim().Trim('"', "'") }
        }
        Write-Host ''
        Write-Host 'Next, start MAGI:'
        Write-Host '  docker compose up -d --build      (or: podman compose up -d --build)'
        Write-Host "Then open http://localhost:$port"
    }
}
catch {
    Stop-Init "could not prepare .env: $($_.Exception.Message)"
}
exit 0

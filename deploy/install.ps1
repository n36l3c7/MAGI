# Installs or restarts MAGI with HTTPS on Docker or Podman. Safe to run again.
# Options: --engine docker|podman, --host NAME, --https-port PORT, --http-port PORT,
# --no-start, --yes, --help (the -HttpsPort spelling works too).

$ErrorActionPreference = 'Stop'

$usage = @'
Usage: powershell -ExecutionPolicy Bypass -File deploy\install.ps1 [options]
  --engine docker|podman  container engine (default: the first one that works)
  --host NAME             host name or address in the certificate (default: this machine)
  --https-port PORT       published HTTPS port (default 8443)
  --http-port PORT        published HTTP port, redirects to HTTPS (default 8080)
  --no-start              prepare .env and the certificate only
  --yes                   never ask questions
  --help                  show this help
'@

function Stop-Install([string]$Message) {
    [Console]::Error.WriteLine("error: $Message")
    exit 1
}

$engine = ''; $hostName = ''; $httpsPort = ''; $httpPort = ''; $start = $true; $ask = $true
$i = 0
while ($i -lt $args.Count) {
    $option = ([string]$args[$i]).TrimStart('-').Replace('-', '').ToLowerInvariant()
    if (@('engine', 'host', 'httpsport', 'httpport') -contains $option) {
        if ($i + 1 -ge $args.Count) { Stop-Install "$($args[$i]) needs a value" }
        $i++
        $value = [string]$args[$i]
        switch ($option) {
            'engine' { $engine = $value }
            'host' { $hostName = $value }
            'httpsport' { $httpsPort = $value }
            'httpport' { $httpPort = $value }
        }
    }
    elseif ($option -eq 'nostart') { $start = $false }
    elseif ($option -eq 'yes') { $ask = $false }
    elseif ($option -eq 'help' -or $option -eq 'h') { Write-Host $usage; exit 0 }
    else { Stop-Install "unknown option: $($args[$i]) (see --help)" }
    $i++
}
if ($engine -and @('docker', 'podman') -notcontains $engine) { Stop-Install '--engine must be docker or podman' }

# Runs a program silently and says whether it succeeded.
function Test-Native([string]$Program, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    & $Program @Arguments 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $root = (Get-Location).ProviderPath
    $utf8 = New-Object System.Text.UTF8Encoding($false)

    # --- engine --------------------------------------------------------------
    $cli = ''
    $composeExe = ''
    $composeArgs = @()
    $problem = "neither 'docker compose' nor 'podman compose' / 'podman-compose' was found"
    if ($engine) { $candidates = @($engine) } else { $candidates = @('docker', 'podman') }
    foreach ($candidate in $candidates) {
        if (-not (Get-Command $candidate -ErrorAction SilentlyContinue)) { continue }
        if (Test-Native $candidate @('compose', 'version')) {
            $exe = $candidate; $prefix = @('compose')
        }
        elseif ($candidate -eq 'podman' -and (Get-Command 'podman-compose' -ErrorAction SilentlyContinue)) {
            $exe = 'podman-compose'; $prefix = @()
        }
        else { continue }
        if (-not (Test-Native $candidate @('info'))) {
            $problem = "$candidate is installed but not reachable (is Docker Desktop or the Podman machine running?)"
            continue
        }
        $cli = $candidate
        $composeExe = $exe
        $composeArgs = $prefix + @('-f', 'compose.yaml', '-f', 'deploy/compose.tls.yml')
        break
    }
    if (-not $cli) { Stop-Install $problem }

    # --- settings ------------------------------------------------------------
    # Value of a non-secret setting in .env, empty when unset.
    function Get-Setting([string]$Name) {
        $value = ''
        if (Test-Path '.env') {
            foreach ($line in [IO.File]::ReadAllLines((Join-Path $root '.env'))) {
                if ($line.StartsWith("$Name=")) { $value = $line.Substring($Name.Length + 1).Trim().Trim('"', "'") }
            }
        }
        return $value
    }
    function Select-First([string[]]$Values) {
        foreach ($value in $Values) { if ($value) { return $value } }
        return ''
    }

    $flags = "$hostName$httpsPort$httpPort"
    $hostName = Select-First @($hostName, (Get-Setting 'MAGI_TLS_HOST'), [System.Net.Dns]::GetHostName())
    $httpsPort = Select-First @($httpsPort, $env:MAGI_HTTPS_PORT, (Get-Setting 'MAGI_HTTPS_PORT'), '8443')
    $httpPort = Select-First @($httpPort, $env:MAGI_WEB_PORT, (Get-Setting 'MAGI_WEB_PORT'), '8080')
    $bind = Select-First @($env:MAGI_WEB_BIND, (Get-Setting 'MAGI_WEB_BIND'), '0.0.0.0')

    if ($hostName -notmatch '^[A-Za-z0-9._:-]+$') { Stop-Install "invalid host name: $hostName" }
    foreach ($port in @($httpsPort, $httpPort)) {
        if ($port -notmatch '^\d{1,5}$' -or [int]$port -lt 1 -or [int]$port -gt 65535) { Stop-Install "invalid port: $port" }
    }
    if ($httpsPort -eq $httpPort) { Stop-Install 'the HTTP and HTTPS ports must differ' }
    $env:MAGI_HTTPS_PORT = $httpsPort
    $env:MAGI_WEB_PORT = $httpPort
    $env:MAGI_WEB_BIND = $bind

    # --- .env ----------------------------------------------------------------
    function New-RandomHex([int]$Bytes) {
        $buffer = New-Object byte[] $Bytes
        $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try { $generator.GetBytes($buffer) } finally { $generator.Dispose() }
        return [BitConverter]::ToString($buffer).Replace('-', '').ToLowerInvariant()
    }

    $newEnv = $false
    if (Test-Path '.env') {
        Write-Host '.env already exists: kept as it is.'
        if (Select-String -Path '.env' -Pattern '^(POSTGRES_PASSWORD=(CHANGE_ME)?|MAGI_SECRET_KEY=)\s*$' -CaseSensitive -Quiet) {
            Stop-Install 'set POSTGRES_PASSWORD and MAGI_SECRET_KEY in .env first'
        }
        if ($flags) {
            Write-Host 'Options given apply to this run only: to keep them set MAGI_TLS_HOST,'
            Write-Host 'MAGI_HTTPS_PORT and MAGI_WEB_PORT in .env.'
        }
    }
    else {
        if (Test-Native $cli @('volume', 'inspect', 'magi_magi-db')) {
            Stop-Install 'a MAGI database volume exists but .env does not. Restore the previous .env: new secrets cannot open the old data.'
        }
        $dbPassword = New-RandomHex 24
        $secretKey = New-RandomHex 48
        $text = New-Object System.Text.StringBuilder
        foreach ($line in [IO.File]::ReadAllLines((Join-Path $root 'env.example'))) {
            if ($line.StartsWith('POSTGRES_PASSWORD=')) { $line = "POSTGRES_PASSWORD=$dbPassword" }
            elseif ($line.StartsWith('DATABASE_URL=')) { $line = $line.Replace('CHANGE_ME', $dbPassword) }
            elseif ($line -eq 'MAGI_SECRET_KEY=') { $line = "MAGI_SECRET_KEY=$secretKey" }
            [void]$text.Append($line).Append("`n")
        }
        [void]$text.Append("`n# Written by the install script.`nMAGI_TLS_HOST=$hostName`nMAGI_HTTPS_PORT=$httpsPort`nMAGI_WEB_PORT=$httpPort`n")
        [IO.File]::WriteAllText((Join-Path $root '.env'), $text.ToString(), $utf8)
        $newEnv = $true
        Write-Host '.env created with new random secrets. Keep a copy somewhere safe.'
    }

    if ($start) {
        & $composeExe @composeArgs build
        if ($LASTEXITCODE -ne 0) { Stop-Install 'the build failed' }
    }

    # --- certificate ---------------------------------------------------------
    $certs = Join-Path $root 'deploy\certs'
    New-Item -ItemType Directory -Force $certs | Out-Null
    $crt = Join-Path $certs 'magi.crt'
    $key = Join-Path $certs 'magi.key'

    function New-Certificate {
        $address = $null
        if ([System.Net.IPAddress]::TryParse($hostName, [ref]$address) -and $hostName -match '[.:]') { $name = "IP:$hostName" }
        else { $name = "DNS:$hostName" }
        $san = "$name,DNS:localhost,IP:127.0.0.1"
        if (Get-Command 'openssl' -ErrorAction SilentlyContinue) {
            $made = Test-Native 'openssl' @('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                '-nodes', '-days', '825', '-subj', '/CN=MAGI', '-addext', "subjectAltName=$san",
                '-addext', 'extendedKeyUsage=serverAuth', '-keyout', $key, '-out', $crt)
            if ($made) { return }
        }
        # No usable openssl here: use the one in the backend image.
        $ErrorActionPreference = 'Continue'
        if (-not $start) {
            & $composeExe @composeArgs build api | Out-Host
        }
        $script = 'openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 -subj /CN=MAGI -addext subjectAltName=$MAGI_SAN -addext extendedKeyUsage=serverAuth -keyout /tmp/k -out /tmp/c 2>/dev/null && cat /tmp/c /tmp/k'
        $pem = (& $cli run --rm -e "MAGI_SAN=$san" --entrypoint sh magi-backend:local -c $script) -join "`n"
        $certificate = [regex]::Match($pem, '(?s)-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----')
        $privateKey = [regex]::Match($pem, '(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----')
        if (-not ($certificate.Success -and $privateKey.Success)) { Stop-Install 'could not generate the certificate' }
        [IO.File]::WriteAllText($crt, $certificate.Value + "`n", $utf8)
        [IO.File]::WriteAllText($key, $privateKey.Value + "`n", $utf8)
    }

    if ((Test-Path $crt -PathType Leaf) -and (Test-Path $key -PathType Leaf)) {
        Write-Host 'Certificate found in deploy\certs: kept.'
    }
    elseif ((Test-Path $crt) -or (Test-Path $key)) {
        Stop-Install 'deploy\certs must hold both magi.crt and magi.key (remove what is there to generate a new pair)'
    }
    else {
        New-Certificate
        Write-Host "Self-signed certificate for $hostName created in deploy\certs."
    }

    $admin = "$composeExe $($composeArgs -join ' ') exec api python -m magi.cli create-admin --username admin"
    if (-not $start) {
        Write-Host 'Prepared. Run the script again without --no-start to start MAGI.'
        exit 0
    }

    # --- start ---------------------------------------------------------------
    & $composeExe @composeArgs up -d
    if ($LASTEXITCODE -ne 0) { Stop-Install 'the stack did not start' }
    # Picks up a replaced certificate and the new address of a recreated API container.
    & $composeExe @composeArgs restart web
    if ($LASTEXITCODE -ne 0) { Stop-Install 'the web container did not restart' }

    Write-Host 'Waiting for MAGI to answer...'
    $healthy = $false
    $probe = $composeArgs + @('exec', '-T', 'web', 'curl', '-fsk', '-o', '/dev/null', 'https://127.0.0.1:8443/health')
    for ($attempt = 0; $attempt -lt 100 -and -not $healthy; $attempt++) {
        $healthy = Test-Native $composeExe $probe
        if (-not $healthy) { Start-Sleep -Seconds 3 }
    }
    if (-not $healthy) { Stop-Install "MAGI did not become healthy; see: $composeExe $($composeArgs -join ' ') logs" }

    $urlHost = $hostName
    if ($hostName.Contains(':')) { $urlHost = "[$hostName]" }
    Write-Host ''
    Write-Host "MAGI is running at https://${urlHost}:$httpsPort"
    Write-Host ''
    Write-Host 'The certificate is self-signed, so the browser warns about it. To use your own, replace'
    Write-Host 'deploy\certs\magi.crt (full chain) and deploy\certs\magi.key, then run this script again.'
    Write-Host ''
    Write-Host 'Create the first administrator (once):'
    Write-Host "  $admin"

    if ($ask -and $newEnv -and -not [Console]::IsInputRedirected) {
        $answer = ''
        try { $answer = Read-Host 'Create it now? [y/N]' } catch { $answer = '' }
        if ($answer -match '^[Yy]') {
            $ErrorActionPreference = 'Continue'
            & $composeExe @composeArgs exec api python -m magi.cli create-admin --username admin
        }
    }
}
finally {
    Pop-Location
}

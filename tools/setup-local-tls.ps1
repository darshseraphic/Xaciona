# SPECRI local TLS bootstrap. Creates a host-local CA and a LAN server certificate.
# Copyright (C) 2026 darshseraphic — SPDX-License-Identifier: AGPL-3.0-only
$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$localAppData = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $HOME 'AppData\Local' }
$dataDirectory = Join-Path $localAppData 'SPECRI\data'
$envFile = Join-Path $projectRoot '.env'
$httpsSetting = $env:SPECRI_HTTPS
if (-not $httpsSetting -and (Test-Path $envFile)) {
    $httpsLine = Get-Content $envFile | Where-Object { $_ -match '^\s*SPECRI_HTTPS\s*=' } | Select-Object -Last 1
    if ($httpsLine) { $httpsSetting = ($httpsLine -split '=', 2)[1].Trim().Trim('"').Trim("'") }
}
if ($httpsSetting -eq '0') { Write-Host 'SPECRI_HTTPS=0: skipping local TLS setup (development/test mode only).' -ForegroundColor Yellow; exit 0 }
if (-not $env:SPECRI_DATA_DIR -and (Test-Path $envFile)) {
    $dataLine = Get-Content $envFile | Where-Object { $_ -match '^\s*SPECRI_DATA_DIR\s*=' } | Select-Object -Last 1
    if ($dataLine) {
        $configured = ($dataLine -split '=', 2)[1].Trim().Trim('"').Trim("'")
        if ($configured) {
            $dataDirectory = if ([IO.Path]::IsPathRooted($configured)) { $configured } else { Join-Path $projectRoot $configured }
        }
    }
}
if ($env:SPECRI_DATA_DIR) { $dataDirectory = if ([IO.Path]::IsPathRooted($env:SPECRI_DATA_DIR)) { $env:SPECRI_DATA_DIR } else { Join-Path $projectRoot $env:SPECRI_DATA_DIR } }
$certDirectory = Join-Path $dataDirectory 'certs'
New-Item -ItemType Directory -Force -Path $certDirectory | Out-Null
# SPECRI stores account credentials, TOTP secrets and leaf TLS keys under this
# directory. Restrict it to the current Windows user and LocalSystem.
$currentUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$icaclsPath = Join-Path $env:SystemRoot 'System32\icacls.exe'
& $icaclsPath $dataDirectory /reset /T /C | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not reset permissions on SPECRI host data directory: $dataDirectory. Protect this directory manually before continuing." }
& $icaclsPath $dataDirectory /inheritance:r /grant:r "${currentUser}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' /T /C | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not restrict permissions on SPECRI host data directory: $dataDirectory. Protect this directory manually before continuing." }
$pfxPath = Join-Path $certDirectory 'server.pfx'
$passwordPath = Join-Path $certDirectory 'server-password.txt'
$rootPath = Join-Path $certDirectory 'root-ca.cer'
$rootPemPath = Join-Path $certDirectory 'root-ca.pem'
$infoPath = Join-Path $certDirectory 'tls-info.json'

Write-Host 'Preparing SPECRI local HTTPS certificate...' -ForegroundColor Cyan

$rootSubject = 'CN=SPECRI Local Network Root CA'
$rootCa = Get-ChildItem Cert:\CurrentUser\My | Where-Object {
    $_.Subject -eq $rootSubject -and $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date).AddDays(30)
} | Sort-Object NotAfter -Descending | Select-Object -First 1

if (-not $rootCa) {
    $rootCa = New-SelfSignedCertificate `
        -Subject $rootSubject `
        -CertStoreLocation 'Cert:\CurrentUser\My' `
        -KeyAlgorithm RSA `
        -KeyLength 3072 `
        -KeyUsage CertSign, CRLSign, DigitalSignature `
        -KeyExportPolicy NonExportable `
        -NotAfter (Get-Date).AddYears(8) `
        -TextExtension @('2.5.29.19={critical}{text}ca=TRUE&pathlength=0')
    Write-Host 'Created a new SPECRI local certificate authority.' -ForegroundColor Yellow
}

Export-Certificate -Cert $rootCa -FilePath $rootPath -Type CERT -Force | Out-Null
$pemBody = [Convert]::ToBase64String($rootCa.RawData, [Base64FormattingOptions]::InsertLineBreaks)
[IO.File]::WriteAllText($rootPemPath, "-----BEGIN CERTIFICATE-----`n$pemBody`n-----END CERTIFICATE-----`n", [Text.Encoding]::ASCII)
Import-Certificate -FilePath $rootPath -CertStoreLocation 'Cert:\CurrentUser\Root' | Out-Null

# Include loopback, the mDNS convenience name, the computer hostname, and current
# private IPv4 addresses so the certificate matches the URL used by each client.
$sanParts = [System.Collections.Generic.List[string]]::new()
$sanParts.Add('DNS=localhost')
$sanParts.Add('DNS=specri.local')
if ($env:COMPUTERNAME) { $sanParts.Add("DNS=$($env:COMPUTERNAME)") }
$sanParts.Add('IPAddress=127.0.0.1')
$sanParts.Add('IPAddress=::1')

$addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
    $_.IPAddress -notmatch '^(127\.|169\.254\.)' -and
    ($_.IPAddress -match '^10\.' -or $_.IPAddress -match '^192\.168\.' -or $_.IPAddress -match '^172\.(1[6-9]|2[0-9]|3[0-1])\.' -or $_.IPAddress -match '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.')
} | Select-Object -ExpandProperty IPAddress -Unique)
foreach ($address in $addresses) { $sanParts.Add("IPAddress=$address") }
$sanExtension = '2.5.29.17={text}' + ($sanParts -join '&')

# Remove stale server leaf certificates. The CA remains stable so client devices
# only need to trust the SPECRI root once; the SAN list is refreshed at every start.
Get-ChildItem Cert:\CurrentUser\My | Where-Object { $_.Subject -eq 'CN=SPECRI LAN HTTPS Server' } | Remove-Item -ErrorAction SilentlyContinue
$serverCertificate = New-SelfSignedCertificate `
    -Subject 'CN=SPECRI LAN HTTPS Server' `
    -CertStoreLocation 'Cert:\CurrentUser\My' `
    -Signer $rootCa `
    -Type SSLServerAuthentication `
    -KeyAlgorithm RSA `
    -KeyLength 2048 `
    -KeyExportPolicy Exportable `
    -KeyUsage DigitalSignature, KeyEncipherment `
    -NotAfter (Get-Date).AddDays(397) `
    -TextExtension @($sanExtension)

# PFX password is an app-local transport secret, protected by the same per-user
# data-directory ACL as the PFX. It is not a substitute for protecting the host account.
$password = ([guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N'))
$securePassword = ConvertTo-SecureString -String $password -AsPlainText -Force
Export-PfxCertificate -Cert $serverCertificate -FilePath $pfxPath -Password $securePassword -Force | Out-Null
[IO.File]::WriteAllText($passwordPath, $password, [Text.Encoding]::ASCII)

$sha = [Security.Cryptography.SHA256]::Create()
try { $fingerprint = ([BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($rootPath)))).Replace('-', ':') }
finally { $sha.Dispose() }
$info = [ordered]@{
    createdAt = (Get-Date).ToUniversalTime().ToString('o')
    rootFingerprintSha256 = $fingerprint
    certificateSubject = $serverCertificate.Subject
    certificateExpiresAt = $serverCertificate.NotAfter.ToUniversalTime().ToString('o')
    lanAddresses = $addresses
    dataDirectory = $dataDirectory
}
$info | ConvertTo-Json -Depth 4 | Set-Content -Path $infoPath -Encoding UTF8

Write-Host 'HTTPS certificate is ready.' -ForegroundColor Green
Write-Host "Host data: $dataDirectory"
Write-Host "Root CA SHA-256: $fingerprint"
Write-Host 'The host browser trusts this CA. Phones/tablets must install root-ca.cer once using the setup portal.'
Write-Host 'Do not export or share the root CA private key.'

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$LegacyDiagnostic = Join-Path $ProjectRoot 'PG6-Storage-Diagnostic.py'
$NewDiagnostic = Join-Path $ProjectRoot 'tools\diagnostics\pg6_storage_diagnostic.py'
$StrayDiff = Join-Path $ProjectRoot 'cls'

if (-not (Test-Path -LiteralPath $NewDiagnostic -PathType Leaf)) {
    throw "The relocated PG-6 diagnostic is missing: $NewDiagnostic"
}

if (Test-Path -LiteralPath $LegacyDiagnostic -PathType Leaf) {
    if (Test-Path -LiteralPath $NewDiagnostic -PathType Leaf) {
        $oldHash = (Get-FileHash -LiteralPath $LegacyDiagnostic -Algorithm SHA256).Hash
        $newHash = (Get-FileHash -LiteralPath $NewDiagnostic -Algorithm SHA256).Hash
        if ($oldHash -ne $newHash) {
            throw 'Both diagnostic paths exist but differ. Nothing was deleted; review them manually.'
        }
        Remove-Item -LiteralPath $LegacyDiagnostic -Force
    }
    else {
        New-Item -ItemType Directory -Path (Split-Path -Parent $NewDiagnostic) -Force | Out-Null
        Move-Item -LiteralPath $LegacyDiagnostic -Destination $NewDiagnostic
    }
    Write-Host 'Relocated the PG-6 storage diagnostic into tools\diagnostics.' -ForegroundColor Green
}

if (Test-Path -LiteralPath $StrayDiff -PathType Leaf) {
    $bytes = [System.IO.File]::ReadAllBytes($StrayDiff)
    $text = [System.Text.Encoding]::UTF8.GetString($bytes)
    if ($text.IndexOf('diff --git a/', [System.StringComparison]::Ordinal) -lt 0) {
        throw "The root 'cls' file does not match the reviewed saved-diff artifact. It was preserved: $StrayDiff"
    }
    Remove-Item -LiteralPath $StrayDiff -Force
    Write-Host "Removed the reviewed stray Git-diff artifact: $StrayDiff" -ForegroundColor Green
}

Write-Host 'XACIONA pre-push repository-readiness cleanup completed.' -ForegroundColor Green
Write-Host "Project: $ProjectRoot"

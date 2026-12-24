[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$LegacySuite = Join-Path $ProjectRoot 'tests\test_api.py'
$ExpectedSha256 = '9A7CC611FF29F42DB988C1B52B9B80335AC0DFA6BA49F6A01B6AB988CC7D3C1B'

$RequiredTests = @(
    'tests\test_01_accounts.py',
    'tests\test_02_messaging.py',
    'tests\test_03_server_uploads.py',
    'tests\test_04_sessions.py',
    'tests\test_05_rate_limits.py',
    'tests\test_06_admin_2fa.py',
    'tests\test_07_security_hygiene.py',
    'tests\test_08_host_csrf.py',
    'tests\test_09_first_run_setup.py',
    'tests\test_10_static_delivery.py',
    'tests\test_11_sidebar_layout.py',
    'tests\test_12_account_controls.py',
    'tests\test_13_polls.py',
    'tests\test_14_security_audit.py',
    'tests\test_15_media_library.py',
    'tests\test_16_conversation_actions.py',
    'tests\test_17_file_upload_approvals.py'
)
foreach ($relative in $RequiredTests) {
    $path = Join-Path $ProjectRoot $relative
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "The split integration test suite is incomplete; refusing to remove the legacy suite: $relative"
    }
}

$GroupedMediaTest = Join-Path $ProjectRoot 'tests\test_02_messaging.py'
if (-not (Select-String -LiteralPath $GroupedMediaTest -SimpleMatch -Quiet 'def test_grouped_media_download_zip_and_deleted_attachment_attribution')) {
    throw 'The replacement grouped-media regression test is missing; legacy suite was preserved.'
}

if (Test-Path -LiteralPath $LegacySuite -PathType Leaf) {
    $actualSha256 = (Get-FileHash -LiteralPath $LegacySuite -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($actualSha256 -ne $ExpectedSha256) {
        throw "tests\test_api.py differs from the reviewed redundant legacy suite (SHA-256 $actualSha256). It was preserved for manual review."
    }
    Remove-Item -LiteralPath $LegacySuite -Force
    Write-Host 'Removed the verified redundant monolithic tests\test_api.py suite.' -ForegroundColor Green
}
else {
    Write-Host 'Legacy monolithic tests\test_api.py is already absent.' -ForegroundColor DarkGreen
}

Write-Host 'PG-8 pre-push test-stability fixes are installed.' -ForegroundColor Green
Write-Host "Project: $ProjectRoot"

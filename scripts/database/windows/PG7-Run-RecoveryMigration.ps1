[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')][string]$PostgreSQLDatabase='xaciona_pg42_test',
    [string]$SQLitePath, [string]$PG71Report, [string]$PG72MarkerApplyReport,
    [string]$PG72KeyApplyReport, [string]$PG72KeyVerifyReport, [string]$PG73VerifyReport,
    [string]$DryRunReport, [string]$StateMigrationReport, [string]$ReportPath,
    [switch]$Apply, [switch]$VerifyOnly
)
Set-StrictMode -Version Latest; $ErrorActionPreference='Stop'
if ($Apply -and $VerifyOnly) { throw 'Choose only -Apply or -VerifyOnly.' }
if ($Apply -and -not $DryRunReport) { throw '-Apply requires -DryRunReport.' }
if ($VerifyOnly -and -not $StateMigrationReport) { throw '-VerifyOnly requires -StateMigrationReport.' }
$Root=[IO.Path]::GetFullPath((Get-Location).Path); $Py=Join-Path $Root '.venv\Scripts\python.exe'; $Cli=Join-Path $Root 'scripts\database\pg7_recovery.py'
$Manifest=Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
if (!(Test-Path $Py) -or !(Test-Path $Cli) -or !(Test-Path $Manifest)) { throw 'PG-7.4 required files are missing.' }
if (-not $SQLitePath) { $SQLitePath=Join-Path $Root 'data\officechat.db' }; $SQLitePath=[IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path $SQLitePath -PathType Leaf)) { throw 'SQLite source database is missing.' }
$Reports=Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'; if (!(Test-Path $Reports)) { throw 'PG-7 reports directory is missing.' }
function Resolve-PG7Report([string]$Path,[string]$Pattern,[string]$Label) { if ($Path) { if (!(Test-Path $Path -PathType Leaf)) { throw "$Label report missing." }; return [IO.Path]::GetFullPath($Path) }; $f=Get-ChildItem $Reports -Filter $Pattern -File | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if (!$f) { throw "$Label report missing." }; return $f.FullName }
$PG71Report=Resolve-PG7Report $PG71Report 'PG71-security-preflight-*.json' 'PG-7.1'
$PG72MarkerApplyReport=Resolve-PG7Report $PG72MarkerApplyReport 'PG72-key-continuity-apply-*.json' 'PG-7.2 marker Apply'
$PG72KeyApplyReport=Resolve-PG7Report $PG72KeyApplyReport 'PG72-key-provision-apply-*.json' 'PG-7.2 key Apply'
$PG72KeyVerifyReport=Resolve-PG7Report $PG72KeyVerifyReport 'PG72-key-provision-verify-only-*.json' 'PG-7.2 key VerifyOnly'
$PG73VerifyReport=Resolve-PG7Report $PG73VerifyReport 'PG73-rate-limit-verify_only-*.json' 'PG-7.3 VerifyOnly'
if ($Apply) { $d=Get-Content $DryRunReport -Raw | ConvertFrom-Json; if ($d.phase -ne 'PG-7.4' -or $d.mode -ne 'dry_run' -or $d.status -ne 'ready_for_apply' -or $d.target.database -ne $PostgreSQLDatabase -or $d.writes_performed -ne $false) { throw 'PG-7.4 dry-run report not accepted.' } }
if ($VerifyOnly) { $a=Get-Content $StateMigrationReport -Raw | ConvertFrom-Json; if ($a.phase -ne 'PG-7.4' -or $a.mode -ne 'apply' -or $a.status -ne 'passed' -or $a.target.database -ne $PostgreSQLDatabase -or $a.data_transaction_committed -ne $true) { throw 'Original PG-7.4 Apply report not accepted.' } }
Import-Module (Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1') -Force -DisableNameChecking
$cred=$null; $envNames=@('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT'); $old=@{}; foreach($n in $envNames){$old[$n]=[Environment]::GetEnvironmentVariable($n,'Process')}
$ts=Get-Date -Format 'yyyyMMdd-HHmmss-fff'; $mode=if($Apply){'apply'}elseif($VerifyOnly){'verify_only'}else{'dry_run'}; if(!$ReportPath){$ReportPath=Join-Path $Reports "PG74-recovery-$mode-$ts-$([guid]::NewGuid().ToString('N').Substring(0,8)).json"}
try {
 $cred=Get-XacionaProtectedCredential -RoleName xaciona_migrator
 $vals=@{XACIONA_DB_BACKEND='postgresql';XACIONA_DB_HOST='127.0.0.1';XACIONA_DB_PORT='5432';XACIONA_DB_NAME=$PostgreSQLDatabase;XACIONA_DB_USER='xaciona_migrator';XACIONA_DB_PASSWORD=$cred.PlainText;XACIONA_DB_POOL_MIN='0';XACIONA_DB_POOL_MAX='1';XACIONA_DB_POOL_TIMEOUT='15'}
 foreach($e in $vals.GetEnumerator()){[Environment]::SetEnvironmentVariable($e.Key,[string]$e.Value,'Process')}
 & 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432; if($LASTEXITCODE -ne 0){throw 'PostgreSQL is not accepting connections.'}
 $args=@($Cli,'--sqlite-path',$SQLitePath,'--target-database',$PostgreSQLDatabase,'--pg71-report',$PG71Report,'--pg72-marker-apply-report',$PG72MarkerApplyReport,'--pg72-key-apply-report',$PG72KeyApplyReport,'--pg72-key-verify-report',$PG72KeyVerifyReport,'--pg73-verify-report',$PG73VerifyReport,'--mode',$mode,'--report',$ReportPath)
 if($Apply){$args+=@('--dry-run-report',[IO.Path]::GetFullPath($DryRunReport))}; if($VerifyOnly){$args+=@('--state-migration-report',[IO.Path]::GetFullPath($StateMigrationReport))}
 & $Py @args; if($LASTEXITCODE -ne 0){throw "PG-7.4 $mode failed. Review $ReportPath"}
 Write-Host "PG-7.4 status: $((Get-Content $ReportPath -Raw | ConvertFrom-Json).status)" -ForegroundColor Green; Write-Host "Report: $ReportPath"
} finally { foreach($n in $envNames){[Environment]::SetEnvironmentVariable($n,$old[$n],'Process')}; if($cred -and $cred.SecureString){$cred.SecureString.Dispose()}; if($cred){$cred.PlainText=$null} }

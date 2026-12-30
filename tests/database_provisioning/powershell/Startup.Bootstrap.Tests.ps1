BeforeAll {
    # Resolve shared paths once in script scope for use by all Describe/It blocks.
    $script:RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
    $script:DatabaseScripts = Join-Path $script:RepoRoot 'scripts\database\windows'

    $modulePath = Join-Path $script:RepoRoot 'scripts\bootstrap\windows\Xaciona.PythonBootstrap.psm1'
    Import-Module -Name $modulePath -Force -ErrorAction Stop
    $manifestPath = Join-Path $script:RepoRoot 'scripts\bootstrap\common\python-installer-manifest.json'
    $script:PythonManifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
}

Describe 'XACIONA pinned Python runtime manifest' {
    It 'accepts the checked-in official CPython manifest' {
        { Assert-XacionaPythonInstallerManifest -Manifest $script:PythonManifest } | Should -Not -Throw
    }

    It 'rejects an installer URL that does not use the exact python.org endpoint' {
        $manifest = $script:PythonManifest | ConvertTo-Json -Depth 10 | ConvertFrom-Json
        $manifest.installer.download_url = 'https://untrusted.example/python-3.14.11-amd64.exe'
        { Assert-XacionaPythonInstallerManifest -Manifest $manifest } | Should -Throw
    }

    It 'rejects a modified installer checksum' {
        $manifest = $script:PythonManifest | ConvertTo-Json -Depth 10 | ConvertFrom-Json
        $manifest.installer.sha256 = ('0' * 64)
        { Assert-XacionaPythonInstallerManifest -Manifest $manifest } | Should -Throw
    }

    It 'rejects a changed publisher or installer filename' {
        $manifest = $script:PythonManifest | ConvertTo-Json -Depth 10 | ConvertFrom-Json
        $manifest.installer.authenticode.expected_signer_simple_name = 'Unknown Publisher'
        { Assert-XacionaPythonInstallerManifest -Manifest $manifest } | Should -Throw
    }
}

Describe 'XACIONA supported Python runtime policy' {
    It 'accepts Python 3.10 through 3.14' {
        foreach ($versionText in @('3.10.14', '3.11.9', '3.12.8', '3.13.17', '3.14.11')) {
            $version = Get-XacionaPythonVersionFromText $versionText
            Test-XacionaPythonVersionSupported -Version $version | Should -BeTrue
        }
    }

    It 'rejects unsupported Python versions' {
        foreach ($versionText in @('3.9.19', '3.15.0', '2.7.18')) {
            $version = Get-XacionaPythonVersionFromText $versionText
            Test-XacionaPythonVersionSupported -Version $version | Should -BeFalse
        }
    }

    It 'rejects version output without a supported CPython version' {
        { Get-XacionaPythonVersionFromText 'Python development build' } | Should -Throw
    }
}

Describe 'XACIONA explicit built-in PowerShell utility loading' {
    It 'explicitly loads Microsoft.PowerShell.Utility in scripts that hash files' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $relativePaths = @(
            'scripts\bootstrap\windows\bootstrap-xaciona.ps1',
            'scripts\bootstrap\windows\ensure-python.ps1',
            'scripts\database\windows\resolve-installer.ps1',
            'scripts\database\windows\install-postgresql.ps1',
            'tests\windows\Invoke-PG2Acceptance.ps1'
        )
        foreach ($relativePath in $relativePaths) {
            $content = Get-Content -LiteralPath (Join-Path $repoRoot $relativePath) -Raw
            $content | Should -Match 'Microsoft\.PowerShell\.Utility\\Microsoft\.PowerShell\.Utility\.psd1'
            $content | Should -Match 'Import-Module -Name \$utilityModuleManifest'
            if ($relativePath -in @('scripts\database\windows\resolve-installer.ps1', 'scripts\database\windows\install-postgresql.ps1')) {
                $content | Should -Match 'Import-Module -Name \$utilityModuleManifest -Scope Local -ErrorAction Stop'
                $content | Should -Not -Match 'Import-Module -Name \$utilityModuleManifest -Force'
            }
        }
    }

    It 'can explicitly load the current host built-in utility module' {
        $utilityManifest = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
        Test-Path -LiteralPath $utilityManifest -PathType Leaf | Should -BeTrue
        { Import-Module -Name $utilityManifest -Force -ErrorAction Stop } | Should -Not -Throw
        (Get-Command -Name Get-FileHash -ErrorAction Stop).Source | Should -Be 'Microsoft.PowerShell.Utility'
    }

    It 'can explicitly load the current host built-in security module' {
        $securityManifest = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1'
        Test-Path -LiteralPath $securityManifest -PathType Leaf | Should -BeTrue
        { Import-Module -Name $securityManifest -Force -ErrorAction Stop } | Should -Not -Throw
        (Get-Command -Name Get-AuthenticodeSignature -ErrorAction Stop).Source | Should -Be 'Microsoft.PowerShell.Security'
    }
}

Describe 'XACIONA declared PowerShell module dependencies' {
    It 'declares Microsoft.PowerShell.Security as a required dependency of the provisioning module' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $manifestPath = Join-Path $repoRoot 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psd1'
        $manifest = Test-ModuleManifest -Path $manifestPath -ErrorAction Stop

        $manifest.Name | Should -Be 'Xaciona.PostgreSQLProvisioning'
        $manifest.RootModule | Should -Be 'Xaciona.PostgreSQLProvisioning.psm1'
        @($manifest.RequiredModules | ForEach-Object { $_.Name }) | Should -Contain 'Microsoft.PowerShell.Security'
        @($manifest.ExportedFunctions.Keys) | Should -Contain 'Assert-XacionaInstallerManifest'
        @($manifest.ExportedFunctions.Keys) | Should -Contain 'Test-XacionaAuthenticodeSignature'
        @($manifest.ExportedFunctions.Keys) | Should -Contain 'Set-XacionaPrivateFileAcl'
    }

    It 'uses explicitly module-qualified Security commands inside the provisioning root module' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $rootPath = Join-Path $repoRoot 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psm1'
        $rootSource = Get-Content -LiteralPath $rootPath -Raw
        $rootSource | Should -Match 'Microsoft\.PowerShell\.Security\\Get-AuthenticodeSignature'
        $rootSource | Should -Match 'Set-XacionaFileSystemDaclOnly'
        $rootSource | Should -Not -Match '(?im)^\s*(?:Microsoft\.PowerShell\.Security\\)?Set-Acl\s'
        $rootSource | Should -Not -Match '(?im)^\s*Import-Module\b'
    }

    It 'uses explicitly module-qualified DPAPI commands inside the credential root module' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $rootPath = Join-Path $repoRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psm1'
        $rootSource = Get-Content -LiteralPath $rootPath -Raw
        $rootSource | Should -Match 'Microsoft\.PowerShell\.Security\\ConvertTo-SecureString'
        $rootSource | Should -Match 'Microsoft\.PowerShell\.Security\\ConvertFrom-SecureString'
        $rootSource | Should -Not -Match '(?im)^\s*Import-Module\b'
    }

    It 'declares Security and the provisioning script module as credential-module dependencies' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $manifestPath = Join-Path $repoRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'

        # Validate semantic correctness with Test-ModuleManifest, but inspect
        # the raw PSD1 data for declared dependency entries. PSModuleInfo's
        # NestedModules collection is populated by Import-Module, not reliably
        # by Test-ModuleManifest across Windows PowerShell versions.
        $manifestInfo = Test-ModuleManifest -Path $manifestPath -ErrorAction Stop
        $manifestInfo.Name | Should -Be 'Xaciona.PostgreSQLCredentials'

        $manifestData = Import-PowerShellDataFile -Path $manifestPath -ErrorAction Stop
        @($manifestData.RequiredModules | ForEach-Object { [string]$_ }) |
            Should -Contain 'Microsoft.PowerShell.Security'

        $nestedNames = @(
            foreach ($entry in @($manifestData.NestedModules)) {
                if ($entry -is [string]) {
                    $leaf = [System.IO.Path]::GetFileName($entry)
                    if ($leaf -match '(?i)\.psm1$') {
                        [System.IO.Path]::GetFileNameWithoutExtension($leaf)
                    }
                    else {
                        $leaf
                    }
                }
                elseif ($null -ne $entry -and $entry.PSObject.Properties['ModuleName']) {
                    [string]$entry.ModuleName
                }
                else {
                    throw ("Unsupported NestedModules manifest entry type: {0}" -f $entry.GetType().FullName)
                }
            }
        )
        $nestedNames | Should -Contain 'Xaciona.PostgreSQLProvisioning'

        $rootModulePath = Join-Path $repoRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psm1'
        $rootModule = Get-Content -LiteralPath $rootModulePath -Raw
        $rootModule | Should -Not -Match '(?im)^\s*Import-Module\b'
    }

    It 'uses the provisioning manifest for standalone consumers and the credential manifest for nested consumers' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        foreach ($relativePath in @('scripts\database\windows\detect-postgresql.ps1', 'scripts\database\windows\resolve-installer.ps1')) {
            $content = Get-Content -LiteralPath (Join-Path $repoRoot $relativePath) -Raw
            $content | Should -Match 'Xaciona\.PostgreSQLProvisioning\.psd1'
            $content | Should -Not -Match 'Xaciona\.PostgreSQLProvisioning\.psm1'
        }
        foreach ($relativePath in @('scripts\database\windows\install-postgresql.ps1', 'scripts\database\windows\ensure-postgresql-service.ps1', 'scripts\database\windows\initialize-xaciona-database.ps1')) {
            $content = Get-Content -LiteralPath (Join-Path $repoRoot $relativePath) -Raw
            $content | Should -Match 'Xaciona\.PostgreSQLCredentials\.psd1'
            $content | Should -Match 'Xaciona\.PostgreSQLProvisioning\.psm1'
            $content | Should -Not -Match 'Import-Module[^\r\n]*Xaciona\.PostgreSQLProvisioning\.psm1'
        }
    }
}

Describe 'XACIONA one-click startup bootstrap scripts' {
    It 'parses every PowerShell bootstrap and database provisioning script' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $scriptRoots = @(
            (Join-Path $repoRoot 'scripts\bootstrap'),
            (Join-Path $repoRoot 'scripts\database'),
            (Join-Path $repoRoot 'tests\windows')
        )
        $files = @()
        foreach ($scriptRoot in $scriptRoots) {
            $files += Get-ChildItem -LiteralPath $scriptRoot -Recurse -File |
                Where-Object { $_.Extension -in @('.ps1', '.psm1', '.psd1') }
        }
        foreach ($file in $files) {
            $tokens = $null
            $parseErrors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile(
                $file.FullName, [ref]$tokens, [ref]$parseErrors
            )
            if (@($parseErrors).Count -gt 0) {
                throw ("PowerShell parser errors in {0}: {1}" -f $file.FullName, (@($parseErrors) -join '; '))
            }
        }
    }

    It 'uses a project virtual environment and installs only changed/missing dependencies' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $bootstrap = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\bootstrap\windows\bootstrap-xaciona.ps1') -Raw
        $bootstrap | Should -Match '\.venv'
        $bootstrap | Should -Match 'requirements_sha256'
        $bootstrap | Should -Match 'pip install'
        $bootstrap | Should -Match 'pip check'
    }


    It 'does not use Windows Store Python aliases or replace reparse-point runtimes' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $resolver = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\bootstrap\windows\ensure-python.ps1') -Raw
        $resolver | Should -Match 'WindowsApps'
        $resolver | Should -Match 'ReparsePoint'
        $module = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\bootstrap\windows\Xaciona.PythonBootstrap.psm1') -Raw
        $module | Should -Match 'WindowsApps'
        $module | Should -Match 'ReparsePoint'
        $module | Should -Match 'import pip'
        $module | Should -Match 'GetTempPath'
        $module | Should -Match '-I \$probePath'
        $module | Should -Not -Match '\-c \$probe'
    }

    It 'requires explicit confirmation before provisioning PostgreSQL in the acceptance harness' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $acceptance = Get-Content -LiteralPath (Join-Path $repoRoot 'tests\windows\Invoke-PG2Acceptance.ps1') -Raw
        $acceptance | Should -Match 'SupportsShouldProcess'
        $acceptance | Should -Match 'ProvisionPostgreSQL'
        $acceptance | Should -Match 'ShouldProcess'
        $acceptance | Should -Match 'PowerShell\\Modules'
    }

    It 'checks the existing project venv and standard per-user Python install paths before installing' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $resolver = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\bootstrap\windows\ensure-python.ps1') -Raw
        $resolver | Should -Match '\.venv\\Scripts\\python\.exe'
        $resolver | Should -Match 'Programs\\Python'
        $resolver | Should -Match 'ProgramFiles'
    }

    It 'probes an installed Python interpreter safely under Windows PowerShell 5.1' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $pythonPath = Join-Path $repoRoot '.venv\Scripts\python.exe'
        if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
            Set-ItResult -Skipped -Because 'No project virtual-environment interpreter is available for the runtime probe.'
            return
        }

        $info = Get-XacionaPythonInterpreterInfo -CommandPath $pythonPath
        $info.Implementation | Should -Be 'cpython'
        $info.Bits | Should -Be 64
        $info.Compatible | Should -BeTrue
    }

    It 'starts the private PostgreSQL runtime by default and leaves SQLite explicit' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $bootstrap = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\bootstrap\windows\bootstrap-xaciona.ps1') -Raw
        $launcher = Get-Content -LiteralPath (Join-Path $repoRoot 'start.bat') -Raw
        $bootstrap | Should -Match 'RuntimeOnly'
        $launcher | Should -Match 'set "NATIVE_COMMAND=start"'
        $launcher | Should -Match 'deployment.windows_native'
        $launcher | Should -Match 'set "XACIONA_DB_BACKEND=sqlite"'
    }
}


Describe 'XACIONA PostgreSQL provisioning script path resolution' {
    It 'does not evaluate PSScriptRoot in a parameter default expression' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $scripts = @(
            'scripts\database\windows\ensure-postgresql.ps1',
            'scripts\database\windows\detect-postgresql.ps1',
            'scripts\database\windows\resolve-installer.ps1',
            'scripts\database\windows\install-postgresql.ps1'
        )
        foreach ($relativePath in $scripts) {
            $content = Get-Content -LiteralPath (Join-Path $repoRoot $relativePath) -Raw
            $parameterBlock = ($content -split 'Set-StrictMode', 2)[0]
            $parameterBlock | Should -Not -Match '\$PSScriptRoot'
            $content | Should -Match '\$scriptDirectory\s*=\s*\[System\.IO\.Path\]::GetDirectoryName'
            $content | Should -Match '\$ManifestPath\s*=\s*Join-Path\s+\$scriptDirectory'
        }
    }

    It 'uses the resolved script directory for the provisioning component paths' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $content = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\database\windows\ensure-postgresql.ps1') -Raw
        $content | Should -Match '\$windowsScripts\s*=\s*\$scriptDirectory'
        $content | Should -Not -Match '\$ManifestPath\s*=\s*\(Join-Path\s+\$PSScriptRoot'
    }
}


Describe 'XACIONA PostgreSQL module-scope preflight' {
    BeforeAll {
        $script:RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $script:DatabaseScripts = Join-Path $script:RepoRoot 'scripts\database\windows'
    }

    It 'loads and invokes installer module functions without starting the installer' {
        $scriptPath = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows\install-postgresql.ps1'
        $result = & $scriptPath -ValidateModulesOnly
        $result.Status | Should -Be 'ModulePreflightPassed'
        $result.InstallerExecuted | Should -BeFalse
    }

    It 'loads and invokes service-manager module functions without touching Windows services' {
        $scriptPath = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows\ensure-postgresql-service.ps1'
        $resultText = & $scriptPath -ValidateModulesOnly -AsJson | Out-String
        $result = $resultText | ConvertFrom-Json
        $result.Status | Should -Be 'ModulePreflightPassed'
        $result.ServiceActionExecuted | Should -BeFalse
    }

    It 'loads and invokes database-initializer module functions without connecting to PostgreSQL' {
        $scriptPath = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows\initialize-xaciona-database.ps1'
        $resultText = & $scriptPath -ValidateModulesOnly -AsJson | Out-String
        $result = $resultText | ConvertFrom-Json
        $result.Status | Should -Be 'ModulePreflightPassed'
        $result.DatabaseInitialized | Should -BeFalse
    }
}


Describe 'XACIONA PostgreSQL consumer module binding discipline' {
    It 'uses module-owned FunctionInfo invocation instead of unqualified external helper names' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $scripts = @(
            'scripts\database\windows\install-postgresql.ps1',
            'scripts\database\windows\ensure-postgresql-service.ps1',
            'scripts\database\windows\initialize-xaciona-database.ps1'
        )
        $externalHelperNames = @(
            'Assert-XacionaInstallerManifest',
            'Get-XacionaSupportedWindowsHostProfile',
            'Get-XacionaPostgreSQLServiceCommandDetails',
            'Test-XacionaPostgreSQLVersion',
            'Test-XacionaAuthenticodeSignature',
            'New-XacionaRandomPassword',
            'Set-XacionaPrivateDirectoryAcl',
            'Set-XacionaPrivateFileAcl',
            'Get-XacionaProtectedCredential',
            'Get-OrCreate-XacionaProtectedCredential',
            'ConvertTo-XacionaSqlLiteral'
        )

        foreach ($relativePath in $scripts) {
            $content = Get-Content -LiteralPath (Join-Path $repoRoot $relativePath) -Raw
            $content | Should -Match 'ExportedFunctions\['
            $content | Should -Match '& \$functionInfo @ArgumentTable'
            foreach ($helperName in $externalHelperNames) {
                $pattern = '(?m)^\s*' + [regex]::Escape($helperName) + '\s+-'
                $content | Should -Not -Match $pattern
            }
        }
    }
}


Describe 'XACIONA PostgreSQL child script path and scope safety' {
    It 'resolves the script directory before importing the credential module in the service manager and initializer' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        foreach ($relativePath in @('scripts\database\windows\ensure-postgresql-service.ps1', 'scripts\database\windows\initialize-xaciona-database.ps1')) {
            $source = Get-Content -LiteralPath (Join-Path $repoRoot $relativePath) -Raw
            $directoryIndex = $source.IndexOf('$scriptDirectory = $null', [StringComparison]::Ordinal)
            $credentialPathText = 'Join-Path $scriptDirectory ' + "'Xaciona.PostgreSQLCredentials.psd1'"
            $credentialPathIndex = $source.IndexOf($credentialPathText, [StringComparison]::Ordinal)
            $directoryIndex | Should -BeGreaterThan -1
            $credentialPathIndex | Should -BeGreaterThan $directoryIndex
        }
    }

    It 'resolves child script paths from its own script directory in the database initializer' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $source = Get-Content -LiteralPath (Join-Path $repoRoot 'scripts\database\windows\initialize-xaciona-database.ps1') -Raw
        $source | Should -Match ('Join-Path ' + [regex]::Escape('$scriptDirectory') + " 'ensure-postgresql-service.ps1'")
        $source | Should -Not -Match ('Join-Path ' + [regex]::Escape('$PSScriptRoot') + " 'ensure-postgresql-service.ps1'")
    }
}

Describe 'XACIONA PostgreSQL port inspection integration' {
    It 'exports the .NET TCP listener inventory from the provisioning module manifest' {
        $manifestPath = Join-Path $script:DatabaseScripts 'Xaciona.PostgreSQLProvisioning.psd1'
        Test-Path -LiteralPath $manifestPath -PathType Leaf | Should -BeTrue
        $manifestData = Import-PowerShellDataFile -Path $manifestPath -ErrorAction Stop
        @($manifestData.FunctionsToExport) | Should -Contain 'Get-XacionaTcpPortListeners'
    }

    It 'uses the module listener inventory in the installer and does not require NetTCPIP' {
        $installerPath = Join-Path $script:DatabaseScripts 'install-postgresql.ps1'
        Test-Path -LiteralPath $installerPath -PathType Leaf | Should -BeTrue
        $source = Get-Content -LiteralPath $installerPath -Raw
        $source | Should -Match "FunctionName 'Get-XacionaTcpPortListeners'"
        $source | Should -Not -Match '\bGet-NetTCPConnection\b'
        $source | Should -Match 'Listener inspection error:'
    }

    It 'uses the same listener inventory in detection and checks the requested port when no cluster exists' {
        $detectorPath = Join-Path $script:DatabaseScripts 'detect-postgresql.ps1'
        Test-Path -LiteralPath $detectorPath -PathType Leaf | Should -BeTrue
        $source = Get-Content -LiteralPath $detectorPath -Raw
        $source | Should -Match 'Get-XacionaTcpPortListeners'
        $source | Should -Match 'RequestedPortListenerCount'
        $source | Should -Match '\$status\s*=\s*''PortConflict'''
    }
}


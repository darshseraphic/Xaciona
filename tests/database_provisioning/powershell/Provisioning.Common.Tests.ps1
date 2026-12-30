# Pester 5/6 separates discovery from test execution. Import modules in
# BeforeAll so their exported commands are available to every It block.
BeforeAll {
    # Keep repository paths in script scope so every Pester It block can use them.
    $script:RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
    $script:DatabaseScripts = Join-Path $script:RepoRoot 'scripts\database\windows'
    $modulePath = Join-Path $script:DatabaseScripts 'Xaciona.PostgreSQLProvisioning.psd1'
    Import-Module -Name $modulePath -Force -ErrorAction Stop
}

Describe 'XACIONA supported Windows host policy' {
    It 'accepts Windows 11 x64 desktop' {
        Test-XacionaSupportedWindowsHost -Caption 'Microsoft Windows 11 Pro' `
            -ProductType 1 -OperatingSystemVersion ([version]'10.0.26100') `
            -ProcessorArchitecture 9 | Should -BeTrue
    }

    It 'accepts Windows Server 2025 x64' {
        Test-XacionaSupportedWindowsHost -Caption 'Microsoft Windows Server 2025 Datacenter' `
            -ProductType 3 -OperatingSystemVersion ([version]'10.0.26100') `
            -ProcessorArchitecture 9 | Should -BeTrue
    }

    It 'rejects Windows 10 and ARM64' {
        Test-XacionaSupportedWindowsHost -Caption 'Microsoft Windows 10 Pro' `
            -ProductType 1 -OperatingSystemVersion ([version]'10.0.19045') `
            -ProcessorArchitecture 9 | Should -BeFalse
        Test-XacionaSupportedWindowsHost -Caption 'Microsoft Windows 11 Pro' `
            -ProductType 1 -OperatingSystemVersion ([version]'10.0.26100') `
            -ProcessorArchitecture 12 | Should -BeFalse
    }
}

Describe 'XACIONA PostgreSQL provisioning common helpers' {
    It 'parses the EDB PostgreSQL version output' {
        (ConvertTo-XacionaPostgreSQLVersion 'postgres (PostgreSQL) 18.7').ToString() | Should -Be '18.7.0'
    }

    It 'accepts the pinned minor and future minors within major 18' {
        Test-XacionaPostgreSQLVersion -VersionText '18.7' | Should -BeTrue
        Test-XacionaPostgreSQLVersion -VersionText '18.8' | Should -BeTrue
    }

    It 'rejects older minors and unapproved major versions' {
        Test-XacionaPostgreSQLVersion -VersionText '18.6' | Should -BeFalse
        Test-XacionaPostgreSQLVersion -VersionText '19.0' | Should -BeFalse
    }

    It 'reads the configured port with auto-conf override' {
        $data = Join-Path $TestDrive 'pgdata'
        New-Item -ItemType Directory -Path $data -Force -Confirm:$false | Out-Null
        Set-Content -LiteralPath (Join-Path $data 'postgresql.conf') -Value "port = 5433`n" -Confirm:$false
        Set-Content -LiteralPath (Join-Path $data 'postgresql.auto.conf') -Value "port = 5544`n" -Confirm:$false
        Get-XacionaPostgreSQLPortFromDataDirectory -DataDirectory $data | Should -Be 5544
    }


    It 'accepts the checked-in installer manifest' {
        $manifestPath = Join-Path $PSScriptRoot '..\..\..\scripts\database\common\installer-manifest.json'
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        { Assert-XacionaInstallerManifest -Manifest $manifest } | Should -Not -Throw
    }

    It 'rejects installer manifests that point away from the official EDB host' {
        $manifestPath = Join-Path $PSScriptRoot '..\..\..\scripts\database\common\installer-manifest.json'
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        $manifest.installer.download_url = 'https://untrusted.example/postgresql/' + $manifest.installer.filename
        { Assert-XacionaInstallerManifest -Manifest $manifest } | Should -Throw
    }

    It 'rejects installer URLs that use a nonstandard HTTPS port' {
        $manifestPath = Join-Path $PSScriptRoot '..\..\..\scripts\database\common\installer-manifest.json'
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        $manifest.installer.download_url = 'https://get.enterprisedb.com:8443/postgresql/' + $manifest.installer.filename
        $manifest.installer.checksum_url = $manifest.installer.download_url + '.sha256'
        { Assert-XacionaInstallerManifest -Manifest $manifest } | Should -Throw
    }

    It 'parses the EDB SHA-256 sidecar and rejects a filename mismatch' {
        $hash = '9ee23b8c189ea41d04c7b65d71cdaead1ed09255ebf038cc6b36e0d1d40b5980'
        $name = 'postgresql-18.7-3-windows-x64.exe'
        Get-XacionaSidecarChecksum -ChecksumText "$hash  $name" -ExpectedFilename $name | Should -Be $hash
        { Get-XacionaSidecarChecksum -ChecksumText "$hash  wrong.exe" -ExpectedFilename $name } | Should -Throw
    }
}

Describe 'XACIONA PostgreSQL service command validation' {
    It 'parses a quoted EDB Windows service command line' {
        $pathName = '"C:\Program Files\PostgreSQL\18\bin\pg_ctl.exe" runservice -N "XacionaPostgreSQL18" -D "C:\ProgramData\XACIONA\PostgreSQL\18\data"'
        $details = Get-XacionaPostgreSQLServiceCommandDetails -PathName $pathName
        $details.PgCtlPath | Should -Match 'pg_ctl\.exe$'
        $details.BinaryDirectory | Should -Match 'PostgreSQL\\18\\bin$'
        $details.DataDirectory | Should -Match 'XACIONA\\PostgreSQL\\18\\data$'
        $details.ServiceName | Should -Be 'XacionaPostgreSQL18'
    }

    It 'rejects service command lines that do not identify pg_ctl and a data directory' {
        { Get-XacionaPostgreSQLServiceCommandDetails -PathName 'C:\Windows\System32\svchost.exe -k netsvcs' } | Should -Throw
    }
}

Describe 'XACIONA generated database bootstrap passwords' {
    It 'generates strong, distinct passwords with required character classes' {
        $first = New-XacionaRandomPassword
        $second = New-XacionaRandomPassword
        $first | Should -Match '^Xa9![A-Za-z0-9!_]+$'
        $first.Length | Should -BeGreaterThan 60
        $second | Should -Not -Be $first
    }
}


Describe 'XACIONA Windows provisioning script syntax' {
    It 'parses every PowerShell provisioning script without syntax errors' {
        $scriptRoot = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows'
        $files = Get-ChildItem -LiteralPath $scriptRoot -Filter '*.ps1' -File
        $files += Get-Item -LiteralPath (Join-Path $scriptRoot 'Xaciona.PostgreSQLProvisioning.psd1')
        foreach ($file in $files) {
            $tokens = $null
            $parseErrors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile(
                $file.FullName, [ref]$tokens, [ref]$parseErrors
            )
            if (@($parseErrors).Count -gt 0) {
                throw ("PowerShell parser errors in {0}: {1}" -f $file.Name, (@($parseErrors) -join '; '))
            }
        }
    }
}


Describe 'XACIONA database credential provider (PG-2.7)' {
    BeforeAll {
        $credentialModule = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
        Import-Module -Name $credentialModule -Force -ErrorAction Stop
    }

    It 'maps only approved PostgreSQL roles to fixed DPAPI credential filenames' {
        Get-XacionaCredentialFileName -RoleName 'postgres' | Should -Be 'postgresql-superuser-bootstrap.dpapi'
        Get-XacionaCredentialFileName -RoleName 'xaciona_app' | Should -Be 'postgresql-xaciona-app.dpapi'
        Get-XacionaCredentialFileName -RoleName 'xaciona_migrator' | Should -Be 'postgresql-xaciona-migrator.dpapi'
        { Get-XacionaCredentialFileName -RoleName 'postgres_admin' } | Should -Throw
    }

    It 'round-trips and reuses a CurrentUser DPAPI credential without rotating it' {
        if ($env:OS -ne 'Windows_NT') {
            Set-ItResult -Skipped -Because 'CurrentUser DPAPI credential verification requires Windows.'
            return
        }

        $originalLocalAppData = $env:LOCALAPPDATA
        $testLocalAppData = Join-Path $TestDrive 'dpapi-localappdata'
        try {
            New-Item -ItemType Directory -Path $testLocalAppData -Force | Out-Null
            $env:LOCALAPPDATA = $testLocalAppData

            $first = Get-OrCreate-XacionaProtectedCredential -RoleName 'xaciona_app'
            $first.Reused | Should -BeFalse
            $first.PlainText | Should -Match '^Xa9![A-Za-z0-9!_]+$'

            $second = Get-OrCreate-XacionaProtectedCredential -RoleName 'xaciona_app'
            $second.Reused | Should -BeTrue
            $second.PlainText | Should -Be $first.PlainText
            $second.Path | Should -Be $first.Path
        }
        finally {
            $env:LOCALAPPDATA = $originalLocalAppData
        }
    }

    It 'escapes SQL string literals' {
        ConvertTo-XacionaSqlLiteral -Value "O'Reilly" | Should -Be "'O''Reilly'"
    }
}

Describe 'XACIONA PG-2.6/PG-2.7 PowerShell syntax' {
    It 'parses every PowerShell database provisioning script and module' {
        $scriptRoot = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows'
        $files = @(Get-ChildItem -LiteralPath $scriptRoot -Filter '*.ps1' -File)
        $files += @(Get-ChildItem -LiteralPath $scriptRoot -Filter '*.psm1' -File)
        $files += @(Get-ChildItem -LiteralPath $scriptRoot -Filter '*.psd1' -File)
        foreach ($file in $files) {
            $tokens = $null
            $parseErrors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile(
                $file.FullName, [ref]$tokens, [ref]$parseErrors
            )
            if (@($parseErrors).Count -gt 0) {
                throw ("PowerShell parser errors in {0}: {1}" -f $file.Name, (@($parseErrors) -join '; '))
            }
        }
    }
}


Describe 'XACIONA PostgreSQL credential module dependency loading' {
    BeforeAll {
        $scriptRoot = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows'
        $manifestPath = Join-Path $scriptRoot 'Xaciona.PostgreSQLCredentials.psd1'
        $script:CredentialProviderModule = Import-Module -Name $manifestPath -Force -PassThru -ErrorAction Stop
    }

    It 'declares provisioning helpers as a nested module rather than importing them at runtime' {
        $nestedNames = @($script:CredentialProviderModule.NestedModules | ForEach-Object { $_.Name })
        $nestedNames | Should -Contain 'Xaciona.PostgreSQLProvisioning'
        $moduleSource = Get-Content -LiteralPath (Join-Path $scriptRoot 'Xaciona.PostgreSQLCredentials.psm1') -Raw
        $moduleSource | Should -Not -Match '(?m)^\s*Import-Module\b'
        $moduleSource | Should -Not -Match 'Invoke-XacionaProvisioningDependency'
    }

    It 'has a valid module manifest with the expected root and nested dependency' {
        $manifestPath = Join-Path $scriptRoot 'Xaciona.PostgreSQLCredentials.psd1'

        # Test-ModuleManifest validates the manifest and returns PSModuleInfo.
        # Its NestedModules property is not the raw manifest declaration on all
        # supported Windows PowerShell versions. Read declarations separately.
        $manifestInfo = Test-ModuleManifest -Path $manifestPath -ErrorAction Stop
        $manifestInfo.Name | Should -Be 'Xaciona.PostgreSQLCredentials'
        $manifestInfo.RootModule | Should -Be 'Xaciona.PostgreSQLCredentials.psm1'

        $manifestData = Import-PowerShellDataFile -Path $manifestPath -ErrorAction Stop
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
    }

    It 'resolves the provisioning ACL helper through the nested module' {
        if ($env:OS -ne 'Windows_NT') {
            Set-ItResult -Skipped -Because 'The DPAPI credential provider is Windows-only.'
            return
        }

        $originalLocalAppData = $env:LOCALAPPDATA
        $testLocalAppData = Join-Path $TestDrive 'localappdata'
        try {
            New-Item -ItemType Directory -Path $testLocalAppData -Force | Out-Null
            $env:LOCALAPPDATA = $testLocalAppData
            $secretsPath = Get-XacionaSecretsDirectory
            Test-Path -LiteralPath $secretsPath -PathType Container | Should -BeTrue
            $secretsPath | Should -Be (Join-Path $testLocalAppData 'XACIONA\Secrets')
        }
        finally {
            $env:LOCALAPPDATA = $originalLocalAppData
        }
    }
}


Describe 'XACIONA PostgreSQL module graph and scope contract' {
    BeforeAll {
        $scriptRoot = Join-Path $PSScriptRoot '..\..\..\scripts\database\windows'
        $credentialManifestPath = Join-Path $scriptRoot 'Xaciona.PostgreSQLCredentials.psd1'
        $script:CredentialModuleForGraph = Import-Module -Name $credentialManifestPath -Global -PassThru -ErrorAction Stop |
            Where-Object { $_.Name -eq 'Xaciona.PostgreSQLCredentials' } |
            Select-Object -First 1
        $script:ProvisioningNestedModuleForGraph = @(
            $script:CredentialModuleForGraph.NestedModules | Where-Object {
                $_.Name -eq 'Xaciona.PostgreSQLProvisioning'
            }
        )
    }

    It 'loads exactly one PostgreSQL provisioning module as a credential-module dependency' {
        $script:CredentialModuleForGraph | Should -Not -BeNullOrEmpty
        $script:ProvisioningNestedModuleForGraph.Count | Should -Be 1
        $expectedModuleBase = [System.IO.Path]::GetFullPath((Split-Path -Parent $credentialManifestPath))
        $actualModuleBase = [System.IO.Path]::GetFullPath($script:ProvisioningNestedModuleForGraph[0].ModuleBase)
        $actualModuleBase | Should -Be $expectedModuleBase
    }

    It 'loads Microsoft.PowerShell.Security through declared RequiredModules dependencies' {
        $provisioningManifestPath = Join-Path $scriptRoot 'Xaciona.PostgreSQLProvisioning.psd1'
        $credentialManifest = Test-ModuleManifest -Path $credentialManifestPath -ErrorAction Stop
        $provisioningManifest = Test-ModuleManifest -Path $provisioningManifestPath -ErrorAction Stop

        @($credentialManifest.RequiredModules | ForEach-Object { $_.Name }) |
            Should -Contain 'Microsoft.PowerShell.Security'
        @($provisioningManifest.RequiredModules | ForEach-Object { $_.Name }) |
            Should -Contain 'Microsoft.PowerShell.Security'

        # RequiredModules are loaded into the global session before the root
        # module. The provisioning root uses module-qualified command names.
        $securityModules = @(Get-Module -Name 'Microsoft.PowerShell.Security' -All)
        $securityModules.Count | Should -BeGreaterThan 0
        $securityCommands = $securityModules[0].ExportedCommands
        $securityCommands.ContainsKey('Get-AuthenticodeSignature') | Should -BeTrue
    }

    It 'resolves Get-AuthenticodeSignature from the nested module while executing an XACIONA provisioning function' {
        $functionInfo = $script:ProvisioningNestedModuleForGraph[0].ExportedFunctions['Test-XacionaAuthenticodeSignature']
        $functionInfo | Should -Not -BeNullOrEmpty
        $unsignedFile = Join-Path $TestDrive 'unsigned-authenticode-probe.ps1'
        Set-Content -LiteralPath $unsignedFile -Value 'Write-Output "XACIONA test"' -Encoding ASCII

        $capturedError = $null
        try {
            & $functionInfo -LiteralPath $unsignedFile -ExpectedSignerSimpleName 'XACIONA_TEST_ONLY' | Out-Null
        }
        catch {
            $capturedError = $_.Exception
        }

        $capturedError | Should -Not -BeNullOrEmpty
        $capturedError.Message | Should -Match 'Installer Authenticode signature is not valid'
    }

    It 'does not access protected ObjectSecurity change-tracking properties' {
        $provisioningModulePath = Join-Path $scriptRoot 'Xaciona.PostgreSQLProvisioning.psm1'
        $source = Get-Content -LiteralPath $provisioningModulePath -Raw

        # These ObjectSecurity properties are protected in .NET, not public.
        # Accessing them from PowerShell fails at runtime on supported .NET versions.
        $source | Should -Not -Match '\$AclObject\.(AccessRulesModified|AuditRulesModified|OwnerModified|GroupModified)\b'

        # DACL construction must not mutate owner, group, or audit sections.
        $source | Should -Not -Match '\$acl\.(SetOwner|SetGroup|AddAuditRule|SetAuditRule|RemoveAuditRule|PurgeAuditRules)\s*\('
        $source | Should -Match '\$AclObject\.AreAccessRulesProtected'
        $source | Should -Match '\$AclObject\.AreAccessRulesCanonical'
    }

    It 'applies a protected file DACL without requesting SACL privileges' {
        if ($env:OS -ne 'Windows_NT') {
            Set-ItResult -Skipped -Because 'Windows ACL verification requires Windows.'
            return
        }

        $functionInfo = $script:ProvisioningNestedModuleForGraph[0].ExportedFunctions['Set-XacionaPrivateFileAcl']
        $functionInfo | Should -Not -BeNullOrEmpty
        $filePath = Join-Path $TestDrive 'module-scope-acl-probe.tmp'
        Set-Content -LiteralPath $filePath -Value 'XACIONA ACL module-scope probe' -Encoding ASCII
        $ownerBefore = (Get-Acl -LiteralPath $filePath).Owner
        { & $functionInfo -LiteralPath $filePath } | Should -Not -Throw
        Test-Path -LiteralPath $filePath -PathType Leaf | Should -BeTrue

        # Get-Acl's default view is Access/Owner/Group; do not request -Audit.
        $acl = Get-Acl -LiteralPath $filePath
        $acl.Owner | Should -Be $ownerBefore
        $acl.AreAccessRulesProtected | Should -BeTrue
        $rules = @($acl.GetAccessRules($true, $false, [System.Security.Principal.SecurityIdentifier]))
        $ruleSids = @($rules | ForEach-Object { $_.IdentityReference.Value })
        $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $ruleSids | Should -Contain $currentSid
        $ruleSids | Should -Contain 'S-1-5-18'
        $expectedRuleCount = if ($currentSid -eq 'S-1-5-18') { 1 } else { 2 }
        $rules.Count | Should -Be $expectedRuleCount
    }

    It 'applies a protected directory DACL with inheritable user and SYSTEM access' {
        if ($env:OS -ne 'Windows_NT') {
            Set-ItResult -Skipped -Because 'Windows ACL verification requires Windows.'
            return
        }

        $functionInfo = $script:ProvisioningNestedModuleForGraph[0].ExportedFunctions['Set-XacionaPrivateDirectoryAcl']
        $functionInfo | Should -Not -BeNullOrEmpty
        $directoryPath = Join-Path $TestDrive 'module-scope-private-directory'
        New-Item -ItemType Directory -Path $directoryPath -Force | Out-Null
        $ownerBefore = (Get-Acl -LiteralPath $directoryPath).Owner
        { & $functionInfo -LiteralPath $directoryPath } | Should -Not -Throw

        $acl = Get-Acl -LiteralPath $directoryPath
        $acl.Owner | Should -Be $ownerBefore
        $acl.AreAccessRulesProtected | Should -BeTrue
        $rules = @($acl.GetAccessRules($true, $false, [System.Security.Principal.SecurityIdentifier]))
        $ruleSids = @($rules | ForEach-Object { $_.IdentityReference.Value })
        $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $ruleSids | Should -Contain $currentSid
        $ruleSids | Should -Contain 'S-1-5-18'
        $expectedRuleCount = if ($currentSid -eq 'S-1-5-18') { 1 } else { 2 }
        $rules.Count | Should -Be $expectedRuleCount
        foreach ($rule in $rules) {
            ($rule.InheritanceFlags -band [System.Security.AccessControl.InheritanceFlags]::ContainerInherit) |
                Should -Be ([System.Security.AccessControl.InheritanceFlags]::ContainerInherit)
            ($rule.InheritanceFlags -band [System.Security.AccessControl.InheritanceFlags]::ObjectInherit) |
                Should -Be ([System.Security.AccessControl.InheritanceFlags]::ObjectInherit)
        }
    }

    It 'exposes installer validation from the nested module without relying on an ambient function name' {
        $functionInfo = $script:ProvisioningNestedModuleForGraph[0].ExportedFunctions['Assert-XacionaInstallerManifest']
        $functionInfo | Should -Not -BeNullOrEmpty
        $manifestPath = Join-Path $scriptRoot '..\common\installer-manifest.json'
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        { & $functionInfo -Manifest $manifest } | Should -Not -Throw
    }

    It 'does not runtime-import the provisioning module from the credentials root module' {
        $modulePath = Join-Path $scriptRoot 'Xaciona.PostgreSQLCredentials.psm1'
        $moduleSource = Get-Content -LiteralPath $modulePath -Raw
        $moduleSource | Should -Not -Match '(?m)^\s*Import-Module\b'
        $manifestSource = Get-Content -LiteralPath $credentialManifestPath -Raw
        $manifestSource | Should -Match "NestedModules\s*=\s*@\('Xaciona\.PostgreSQLProvisioning\.psm1'\)"
    }

    It 'keeps standalone detector and resolver imports local and non-forced' {
        foreach ($relativePath in @('detect-postgresql.ps1', 'resolve-installer.ps1')) {
            $source = Get-Content -LiteralPath (Join-Path $scriptRoot $relativePath) -Raw
            $source | Should -Match 'Import-Module -Name \$provisioningModulePath -Scope Local -DisableNameChecking -PassThru -ErrorAction Stop'
            $source | Should -Not -Match 'Import-Module[^\r\n]*Xaciona\.PostgreSQLProvisioning\.psm1[^\r\n]*-Force'
            $source | Should -Match '\$Module\.ExportedFunctions\[\$FunctionName\]'
            $source | Should -Match '& \$functionInfo @ArgumentTable'
        }
    }
}


Describe 'XACIONA PostgreSQL module dependency import contract' {
    It 'keeps the credential manifest as the only provisioning dependency import' {
        $repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $scriptsRoot = Join-Path $repoRoot 'scripts\database\windows'
        $credentialSource = Get-Content -LiteralPath (Join-Path $scriptsRoot 'Xaciona.PostgreSQLCredentials.psm1') -Raw
        $credentialManifest = Get-Content -LiteralPath (Join-Path $scriptsRoot 'Xaciona.PostgreSQLCredentials.psd1') -Raw
        $credentialSource | Should -Not -Match '(?m)^\s*Import-Module\b'
        $credentialManifest | Should -Match "NestedModules\s*=\s*@\('Xaciona\.PostgreSQLProvisioning\.psm1'\)"

        foreach ($relativePath in @('install-postgresql.ps1', 'ensure-postgresql-service.ps1', 'initialize-xaciona-database.ps1')) {
            $source = Get-Content -LiteralPath (Join-Path $scriptsRoot $relativePath) -Raw
            $source | Should -Match "Xaciona\.PostgreSQLCredentials\.psd1"
            $source | Should -Not -Match "Import-Module[^\r\n]*Xaciona\.PostgreSQLProvisioning\.psm1[^\r\n]*-Force"
        }
    }
}

Describe 'XACIONA local TCP listener inventory' {
    It 'finds an active IPv4 listener using the .NET API without NetTCPIP cmdlets' {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
        try {
            $listener.Start()
            $port = [int]$listener.LocalEndpoint.Port
            $found = @(Get-XacionaTcpPortListeners -Port $port)

            $found.Count | Should -BeGreaterThan 0
            @($found | Where-Object { $_ -is [System.Net.IPEndPoint] }).Count | Should -Be $found.Count
            @($found | Where-Object { [int]$_.Port -eq $port }).Count | Should -Be $found.Count
            @($found | Where-Object { [System.Net.IPAddress]::IsLoopback($_.Address) }).Count | Should -BeGreaterThan 0
        }
        finally {
            $listener.Stop()
        }
    }

    It 'does not depend on Get-NetTCPConnection in the provisioning module' {
        $modulePath = Join-Path $script:DatabaseScripts 'Xaciona.PostgreSQLProvisioning.psm1'
        Test-Path -LiteralPath $modulePath -PathType Leaf | Should -BeTrue
        $source = Get-Content -LiteralPath $modulePath -Raw
        $source | Should -Match 'IPGlobalProperties.*GetIPGlobalProperties|GetIPGlobalProperties\(\)'
        $source | Should -Match 'GetActiveTcpListeners\(\)'
        $source | Should -Not -Match '\bGet-NetTCPConnection\b'
    }
}


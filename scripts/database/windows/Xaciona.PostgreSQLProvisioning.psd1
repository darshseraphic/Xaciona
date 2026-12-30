@{
    RootModule        = 'Xaciona.PostgreSQLProvisioning.psm1'
    ModuleVersion     = '1.0.0'
    GUID              = 'd54c71a9-0f34-4d8c-93d6-0d83e9e9a718'
    Author            = 'XACIONA'
    CompanyName       = 'XACIONA'
    Copyright         = '(c) XACIONA. All rights reserved.'
    Description       = 'Shared PostgreSQL provisioning functions and their built-in Windows security dependency.'
    PowerShellVersion = '5.1'
    # RequiredModules are loaded into the global session before this module.
    # The root module calls Security commands with explicit module qualification,
    # so resolution does not depend on caller/module scope or auto-loading.
    RequiredModules   = @('Microsoft.PowerShell.Security')
    FunctionsToExport = @(
        'Test-XacionaSupportedWindowsHost',
        'Get-XacionaSupportedWindowsHostProfile',
        'ConvertTo-XacionaPostgreSQLVersion',
        'Test-XacionaPostgreSQLVersion',
        'Get-XacionaPostgreSQLPortFromDataDirectory',
        'Get-XacionaTcpPortListeners',
        'Test-XacionaTcpPortListener',
        'Assert-XacionaInstallerManifest',
        'Get-XacionaSidecarChecksum',
        'Test-XacionaAuthenticodeSignature',
        'Set-XacionaPrivateDirectoryAcl',
        'Get-XacionaPostgreSQLServiceCommandDetails',
        'New-XacionaRandomPassword',
        'Set-XacionaPrivateFileAcl'
    )
    CmdletsToExport   = @()
    VariablesToExport = @()
    AliasesToExport   = @()
    PrivateData       = @{}
}

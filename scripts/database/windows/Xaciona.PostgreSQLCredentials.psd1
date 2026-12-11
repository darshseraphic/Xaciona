@{
    RootModule        = 'Xaciona.PostgreSQLCredentials.psm1'
    ModuleVersion     = '1.0.0'
    GUID              = 'a9d7d16a-1a73-45db-8eaf-26ba2c77e403'
    Author            = 'XACIONA'
    CompanyName       = 'XACIONA'
    Copyright         = '(c) XACIONA. All rights reserved.'
    Description       = 'Windows DPAPI credential storage for XACIONA PostgreSQL provisioning.'
    PowerShellVersion = '5.1'
    RequiredModules   = @('Microsoft.PowerShell.Security')
    NestedModules     = @('Xaciona.PostgreSQLProvisioning.psm1')
    FunctionsToExport = @(
        'Get-XacionaCredentialFileName',
        'Get-XacionaSecretsDirectory',
        'ConvertTo-XacionaSecretPlainText',
        'Get-XacionaProtectedCredential',
        'Get-OrCreate-XacionaProtectedCredential',
        'Write-XacionaCredentialIndex',
        'ConvertTo-XacionaSqlLiteral'
    )
    CmdletsToExport   = @()
    VariablesToExport = @()
    AliasesToExport   = @()
    PrivateData       = @{}
}

# Pure byte-offset planning. The caller owns all file access.
function Get-XacionaHostsPlan([byte[]]$Bytes, [string]$Action) {
    if ($Action -notin @('add','remove')) { throw 'Invalid action.' }
    if ($Bytes.Length -gt 1048576 -or $Bytes -contains 0) { throw 'Unsupported hosts encoding or size.' }
    $encoding = [Text.Encoding]::GetEncoding(28591)
    $content = $encoding.GetString($Bytes)
    $entry = '127.0.0.1 xaciona.local # XACIONA managed local HTTPS'
    $managed = @()
    $conflict = $false
    $found = $false
    foreach ($line in [regex]::Matches($content, '[^\r\n]+')) {
        $value = $line.Value
        if ($line.Index -eq 0) { $value = $value -replace '^\u00ef\u00bb\u00bf', '' }
        if ($value -ceq $entry) { $managed += $line }
        $fields = (($value -split '#', 2)[0]).Trim() -split '\s+'
        if ($fields.Count -lt 2) { continue }
        for ($i = 1; $i -lt $fields.Count; $i++) {
            if ($fields[$i].TrimEnd('.').Equals('xaciona.local', [StringComparison]::OrdinalIgnoreCase)) {
                $found = $true
                if ($fields[0] -cne '127.0.0.1') { $conflict = $true }
            }
        }
    }
    if (($Action -eq 'add' -and $conflict) -or $managed.Count -gt 1) { return @{ kind = 'conflict' } }
    if ($Action -eq 'add') {
        if ($found) { return @{ kind = 'none' } }
        $prefix = ''
        if ($Bytes.Length -gt 0 -and $Bytes[-1] -ne 10) { $prefix = "`r`n" }
        return @{ kind = 'append'; offset = $Bytes.Length; text = $prefix + $entry + "`r`n" }
    }
    if ($managed.Count -eq 0) { return @{ kind = 'none' } }
    return @{ kind = 'erase'; offset = $managed[0].Index; length = $managed[0].Length }
}

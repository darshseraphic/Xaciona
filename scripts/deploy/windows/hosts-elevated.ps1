# Executed as an encoded, narrowly scoped elevated command. No caller paths.
$ErrorActionPreference = 'Stop'
try {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 1 }
    if ($Action -notin @('add','remove')) { exit 1 }
    $windows = [Environment]::GetFolderPath([Environment+SpecialFolder]::Windows)
    $path = [IO.Path]::Combine($windows, 'System32\drivers\etc\hosts')
    if (([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) -ne 0) { exit 1 }
    $stream = [IO.File]::Open($path, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::Read)
    try {
        if ($stream.Length -gt 1048576) { exit 1 }
        $bytes = [byte[]]::new([int]$stream.Length)
        $read = 0
        while ($read -lt $bytes.Length) {
            $n = $stream.Read($bytes, $read, $bytes.Length - $read)
            if ($n -eq 0) { exit 1 }
            $read += $n
        }
        $plan = Get-XacionaHostsPlan $bytes $Action
        if ($plan.kind -eq 'conflict') { exit 2 }
        if ($plan.kind -eq 'append') {
            $data = [Text.Encoding]::ASCII.GetBytes($plan.text)
            $stream.Position = $plan.offset
            $stream.Write($data, 0, $data.Length)
        } elseif ($plan.kind -eq 'erase') {
            $end = $plan.offset + $plan.length
            # Truncate only our final line. Preserve every unrelated byte.
            $tail = [Text.Encoding]::ASCII.GetString($bytes, $end, $bytes.Length - $end)
            if ($tail -match '^\r?\n?$') {
                $stream.SetLength($plan.offset)
            } else {
                $spaces = [Text.Encoding]::ASCII.GetBytes(' ' * $plan.length)
                $stream.Position = $plan.offset
                $stream.Write($spaces, 0, $spaces.Length)
            }
        }
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    exit 0
} catch { exit 1 }

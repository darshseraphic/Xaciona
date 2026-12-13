# XACIONA PostgreSQL installer diagnostics

## What this patch changes

- Keeps PostgreSQL installation settings and passwords in the ACL-protected EDB `key=value` option file.
- Passes EDB's documented `--debuglevel 4` and `--debugtrace` switches directly to the installer process. The trace path is quoted; PostgreSQL and Windows service passwords are not placed on the process command line.
- On installer failure, moves the debug trace into `C:\ProgramData\XACIONA\Provisioning\Diagnostics` and applies a private file ACL.
- Also copies a recent `%TEMP%\install-postgresql.log`, `installbuilder_installer*.log`, or `bitrock_installer*.log` into that private diagnostics directory. These logs can contain secrets, so the copy is ACL-protected and should be redacted before sharing.
- Leaves EDB's original `%TEMP%` log untouched. The temporary XACIONA option file is deleted by the existing `finally` block.
- Does not change the pinned installer, checksum, install paths, data paths, service name, port, credential generation, SQLite selection, frontend, or API routes.

## Why it is needed

The previous implementation placed `debuglevel=4` and `debugtrace=...` only in the option file. The project regression test and the diagnostics patch contract require EDB's documented `--debuglevel` and `--debugtrace` command-line parameters. When no debug trace is emitted, the installer now preserves the standard EDB `%TEMP%` logs from the current run instead of reporting only an exit code.

## Where to find diagnostics

On failure, inspect the path printed by XACIONA. Protected diagnostic artifacts are stored under:

`C:\ProgramData\XACIONA\Provisioning\Diagnostics`

If XACIONA reports that no diagnostics were captured, inspect `%TEMP%` manually for `install-postgresql.log`, `installbuilder_installer*.log`, or `bitrock_installer*.log`.

## Sensitive diagnostic output

EDB installation logs and debug traces may contain the PostgreSQL superuser password. Do not upload or paste the full files. Review them locally and share only the relevant error lines after redacting passwords, connection strings, usernames if desired, and personal paths.

## Validation boundary

The Python structural test suite verifies that the installer call includes EDB debug switches, that only a recent EDB log is copied, and that copied artifacts receive a private ACL. This environment does not include Windows PowerShell or the EDB installer, so actual PostgreSQL installation must still be verified on the target Windows machine. This patch improves diagnostics and corrects the code/test mismatch; it does not claim to resolve every possible EDB installation failure without the target machine's installer log.

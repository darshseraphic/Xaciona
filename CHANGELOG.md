# Change log

- Fix a false-negative `ListenerOwnerUnknown` result when Windows withholds `Win32_Process.ExecutablePath` for the PostgreSQL service-owned listener process.
- Add strict process-parent and service-path corroboration as a fallback.
- Preserve fail-closed behavior whenever the exact service process chain cannot be verified.

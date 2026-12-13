# PG-2 EDB installer diagnostic-switch correction

This patch moves `debuglevel=4` and `debugtrace=<path>` out of the option file and passes them as EDB installer command-line options. EDB documents `--debuglevel` and `--debugtrace` as command-line parameters. The protected option file continues to carry ordinary `key=value` entries, including the superuser and Windows service-account passwords.

This is a diagnostic correction, not a root-cause fix for the `Unknown option` dialog. The next useful evidence is `%TEMP%\install-postgresql.log` and the protected debug trace from one attempt. Redact secrets before sharing excerpts.

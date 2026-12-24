# XACIONA diagnostics

Operator-only diagnostic utilities live here rather than in the project root.

## PG-6 storage diagnostic

`pg6_storage_diagnostic.py` checks SQLite file/upload metadata against physical
storage objects. It opens SQLite in read-only/query-only mode, does not read file
contents, and does not modify database or blob storage.

Example (PowerShell):

```powershell
python .\tools\diagnostics\pg6_storage_diagnostic.py `
  --database .\data\officechat.db `
  --data-dir .\data
```

Example (Linux/macOS):

```sh
python3 tools/diagnostics/pg6_storage_diagnostic.py \
  --database ./data/officechat.db \
  --data-dir ./data
```

The tool prints a JSON report to stdout and exits with status `0` when the
inspected storage is consistent, or `2` when an issue/diagnostic error is found.
Review the report before making any manual reconciliation decision.

# XACIONA Startup and Connectivity Troubleshooting

## Default Windows launch

`start.bat` starts XACIONA with HTTPS on port `8484`. Open the complete URL printed in the console, normally:

- On the server computer: `https://localhost:8484`
- By local hostname: `https://xaciona.local:8484`
- From another device on the LAN: `https://<server-LAN-IP>:8484`

Keep the port number. `xaciona.local` is a hostname, not a port mapping; omitting `:8484` makes the browser try its default HTTP/HTTPS port instead of the XACIONA listener.

A self-signed HTTPS certificate triggers a browser warning on first use. That warning is different from a connection timeout. For managed deployments, use a certificate trusted by your devices.

## Check whether the application is listening

On the server computer, open:

`https://localhost:8484/healthz`

A healthy application returns:

```json
{"status":"ok"}
```

The endpoint deliberately does not reveal database paths, keys, IP addresses, or account information.

If the local health check works but `xaciona.local` does not, the application is running; investigate mDNS/name resolution or the network firewall. Try the LAN IP printed in the startup console. If localhost works but other devices cannot connect, allow the Python environment's XACIONA process through the host firewall for the selected private network and TCP port `8484`.

If the local health check does not connect, inspect the XACIONA console:

- `Application startup complete` means the ASGI application finished startup.
- An address/port-in-use error means another process already owns that port. Stop the other instance or launch with a different `--port`.
- A rate-limit key integrity error means `data/rate_limit.key` and `data/officechat.db` are not a matching pair. Restore both from the same backup generation; do not delete or regenerate the key to bypass the check.
- A dependency import error means the virtual environment is incomplete. Run `start.bat` again so it can install `requirements.txt`, or install the requirements manually into the same `.venv` Python interpreter.

## Maintenance and startup

Large upload directories and old message histories can require disk and database work. XACIONA now performs this housekeeping in a background worker, beginning after the listener has started, instead of synchronously blocking the initial HTTP listener startup. Errors in an individual housekeeping pass are logged and do not intentionally take the listener offline.

## Useful checks

From the project directory, run:

```powershell
.\.venv\Scripts\python.exe -m py_compile run.py app\main.py app\db.py app\rate_limit.py
```

To select a different port for a temporary test:

```powershell
.\.venv\Scripts\python.exe run.py --https --port 8485
```

Then use the exact URL `https://localhost:8485`.

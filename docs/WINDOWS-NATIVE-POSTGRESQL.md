# Native Windows PostgreSQL deployment

Double-click `start.bat` from a 64-bit Windows checkout. Windows PowerShell 5.1,
internet access and enough local disk for the PostgreSQL distribution are required
on first use. The Python bootstrap uses the current user's environment. The
launcher does not install a Windows service or use an existing PostgreSQL server.
It binds PostgreSQL to IPv4 loopback on a selected private port and serves the
application at [https://xaciona.local:8484/](https://xaciona.local:8484/).
The default IPv4 web listener is `0.0.0.0:8484`, with application admission
restricted to loopback and verified LAN subnets. `XACIONA_WEB_PORT` can change
the web port. `--no-lan` binds to loopback only.

The first web launch creates a separate installation-specific web CA and asks
you to type `TRUST` before adding its public certificate to your Windows
CurrentUser trusted roots. This trust applies to other applications using that
user's Windows trust store too. Review the displayed SHA-256 fingerprint before
accepting. The private CA key is DPAPI protected. PostgreSQL TLS uses its own
separate CA and remains `verify-full`.

`.local` is reserved for multicast DNS and may conflict with another device.
XACIONA requests consent and UAC to append its exact marked entry to the Windows
hosts file when needed. It preserves unrelated bytes, checks for conflicting
entries and verifies the Windows resolver response. It never changes DNS or
network settings. The normal default browser opens without profile, resolver or
proxy arguments. The entry applies to all users and browser profiles on this
computer. Browser or enterprise proxy policies may still prevent local access.
If resolution conflicts, elevation is declined or verification fails, startup
explicitly announces and uses
[https://xaciona.localhost:8484/](https://xaciona.localhost:8484/) as a fallback.
This special-use name normally resolves to loopback without mDNS. Browser and
resolver behavior can vary. `start.bat --repair-web-hosts` requests repair and
`start.bat --remove-web-hosts` requests removal of only the exact managed entry.
Use the latter during an approved uninstall. Existing unmanaged entries are
preserved. No browser profiles are edited.

Edge and Chrome use Windows trust for locally installed roots. Current Firefox
versions also support Windows third-party roots by default. If Firefox does not
trust the CA, check its Privacy & Security → Certificates setting for allowing
third-party roots and any organization policy. XACIONA does not override browser
policies or modify Firefox profiles. A policy disabling enterprise roots must be
resolved by the browser administrator. Do not bypass certificate warnings.
On an unmanaged computer, `start.bat --enable-firefox-windows-roots` offers an
explicit opt-in to the Windows CurrentUser Firefox enterprise-roots policy.
It affects all Firefox profiles and permits other Windows roots as well. It
refuses to change any existing Firefox policy or detected policies.json.
`start.bat --remove-firefox-windows-roots` removes only a recorded, unchanged
XACIONA policy value. Restart Firefox after changing the policy. If policy
management is in use, have the administrator merge `Certificates.ImportEnterpriseRoots`
into the existing policy instead.

`start.bat --web-status` checks current-user trust. With XACIONA stopped,
`start.bat --trust-web-certificate` and `--untrust-web-certificate` request
explicit consent to add or remove the active public CA. A leaf renews under the
same CA before expiry. `start.bat --rotate-web-ca` stages a new CA, requests
trust, then activates it. Old generations and trust entries are preserved.
Remove obsolete roots through Windows certificate management only after checking
their fingerprints and confirming no other installation uses them. For headless
operation, `start.bat --no-browser` serves HTTPS without changing the trust store.
If verification fails, check the Windows clock, browser policy and CurrentUser
trust; use the explicit fallback only if appropriate. Never bypass TLS warnings.

## Storage and identity

The default home is `%LOCALAPPDATA%\XACIONA\native-postgresql`. Set
`XACIONA_NATIVE_HOME` to a separate absolute path before first launch to use
another location. The home must be outside the checkout and must have a
protected DACL granting access only to the current user, SYSTEM and
Administrators. The launcher creates that DACL for a new home and refuses to
change existing ACLs. Do not put the home in a synchronized folder.

The home contains the verified runtime, `cluster`, `application` (including
files, uploads_tmp and security keys), `credentials`, `tls`, `web-tls`, `logs` and
installation metadata. The installation marker binds the checkout, private
port and cluster system identifier. The application uses the restricted
`xaciona_app` role. Schema changes use `xaciona_migrator` through the
existing migration runner. Credentials are generated per installation and
protected by Windows CurrentUser DPAPI. Use the same Windows profile on restart.
The generated PostgreSQL CA private key is discarded after issuance. The
server certificate covers 127.0.0.1 and localhost, and clients require
`verify-full` with GSS encryption disabled.

The runtime is the [EDB Windows binary distribution](https://www.enterprisedb.com/download-postgresql-binaries).
The launcher pins PostgreSQL 18.7 and verifies the [published SHA-256](https://get.enterprisedb.com/postgresql/postgresql-18.7-4-windows-x64-binaries.zip.sha256)
before extraction. Distribution notices are retained. An offline copy can be
selected with `XACIONA_NATIVE_ARCHIVE` using an absolute path. It must match
the same pin. Runtime files are checked against the installation manifest on
each start.

## Operation and recovery

`start.bat --status` reports the private cluster status. `start.bat --stop`
requests a graceful application shutdown and stops the verified private
cluster. Ctrl+C also closes the application and its database pool. Use
`start.bat --prepare-postgresql` to prepare or resume the private database
without launching the application. First startup prompts for an administrator.
`start.bat --create-admin` can provision one explicitly after preparation.
There is no default password.

An interrupted initialization with incomplete or conflicting state fails closed.
Preserve the home and inspect its metadata and local PostgreSQL log. Do not
delete the cluster, regenerate credentials, or replace keys to bypass an error.
If the selected port is occupied, do not stop the other process. Restore the
matching installation or select a new, empty home for a separate installation.
Certificate expiration also requires an explicitly coordinated certificate
replacement and restart. The launcher never silently rotates existing keys.

For a complete offline backup, stop XACIONA with `start.bat --stop` and
confirm `--status` reports stopped. Back up the entire home together, including
the cluster, application storage, TLS, DPAPI bundle and marker. Protect and
encrypt the backup using your approved storage mechanism. Preserve the
Windows profile and its DPAPI recovery material using your organization's
approved process. A copied DPAPI bundle alone may be unusable in another
profile. Keep the original backup intact. To recover, restore the complete
matching home to its original absolute path under the original profile after
preserving any existing installation separately. Start with
`--prepare-postgresql` to validate identity, TLS and schema before starting
the application. Test recovery in an isolated Windows profile and location only
with an approved plan for the bound path and DPAPI identity. Do not restore
individual key files from an unrelated backup.

## Legacy SQLite and Docker

Existing SQLite data and keys remain untouched. Use `start.bat --sqlite-only`
to explicitly launch the legacy installation. To transfer its data, follow
the [SQLite migration procedure](SQLITE-TO-POSTGRESQL.md). Migration is a
separate authorized operation and retains the five historical PG-6 payload
exclusions. Never switch a live installation after PostgreSQL accepts writes
without reconciling those writes.

`start.bat --compose` selects the optional [Docker deployment](DOCKER-DEPLOYMENT.md).
The native launcher does not manage `postgresql-x64-18`, its databases, or
existing Windows credentials.

## Automatic private LAN access

Normal `start.bat` listens on IPv4 `0.0.0.0:8484` using HTTPS. The
application admits loopback and verified local subnets only. It discovers
active physical Wi-Fi and Ethernet interfaces in the background. Multiple eligible interfaces are supported. VPN, virtual,
disconnected, APIPA and non-RFC1918 addresses are excluded. Public-profile
interfaces require explicit consent. Only mark a
network Private in Windows Settings if you trust it.

The launcher verifies an HTTPS certificate with IP SANs for the selected
addresses and a firewall rule per subnet, scoped to the application, local
address, TCP web port and network profile. Windows may request UAC approval.
Local HTTPS continues while approval is pending or if LAN setup fails. A
declined firewall attempt is remembered. Use `--lan` to retry. Existing
matching rules and certificates are reused. PostgreSQL remains loopback-only.

After verification the console prints the LAN IP URLs and public CA
fingerprint. Use `start.bat --network-diagnostics` for read-only inspection.
The host entry `http://xaciona.local:8484/` and printed HTTP IP URLs redirect
to HTTPS on the same port. They never
serves login or session traffic over plaintext. Devices still need to trust
the installation CA for the redirected HTTPS connection.

On a trusted Public-profile network, normal startup asks for approval in a
Windows Yes/No dialog. When Windows supplies the adapter, network name and
gateway identity, approval is saved for future launches on that network.
Changes to the network identity or subnet require new approval. If identity
is unavailable, approval is required for each launch. Approve the scoped
Windows Firewall prompt if shown. Do not approve an untrusted network.
Use `start.bat --lan` to select interfaces or retry manually. If an older
installation's CA cannot sign LAN addresses, the launcher creates a separate
protected LAN CA automatically after LAN access is approved. Existing CA
material is preserved, including inaccessible older directories. Transfer and verify only its public certificate as described
below. The Windows hosts entry does not resolve the name on other devices.
The Windows hosts entry for `xaciona.local` applies only to the host. Use the
displayed IP URL on other devices. DHCP changes can alter the address. The
launcher suspends LAN admission while revalidating changed interfaces, while
local HTTPS continues. Use `--no-lan` to restore loopback-only binding and
remove managed rules. If a prior firewall scope conflicts, stop XACIONA,
run `start.bat --disable-lan`, then `--lan` to retry.
A DHCP reservation can provide a stable address if you manage the router.

New web CAs permit loopback and private IP SANs. If an older installation's
CA permits loopback only, use `--lan` to explicitly approve a separate LAN
CA, or reuse the existing compatible LAN CA. Existing authorities and old
certificate generations are preserved. PostgreSQL TLS remains independent.

For each trusted phone, tablet or computer, download the displayed
`http://<LAN-IP>:8484/xaciona-ca.cer` or transfer **only** the public
`ca.cer` through a trusted channel. Compare its SHA-256 fingerprint with
the one shown independently on the XACIONA host before installing it as a
trusted CA using the device's certificate settings. The HTTP download alone
cannot authenticate the certificate. iOS may additionally require enabling full
trust under Certificate Trust Settings. Android and managed devices may
restrict user CAs. Never transfer `ca-key.dpapi`, `server.key`, credentials or
the installation directory. Open the displayed HTTPS URL and sign in normally.
If a device cannot trust a user CA, use an administrator-managed trusted
certificate deployment instead of bypassing a browser warning.

Stop XACIONA and run `start.bat --no-lan` to remember loopback-only operation
and remove its managed firewall rules after local startup. Approve the scoped
UAC removal if prompted. Use `--lan` to enable it again. The standalone
`--disable-lan` command removes the managed rules while XACIONA is stopped.
To remove the LAN CA from a client,
use its certificate settings and verify the fingerprint first. The protected
LAN CA remains on the host for future launches.

### Diagnose another device

Run `start.bat --network-diagnostics` for read-only Windows interface, listener,
firewall, resolver, mDNS, public certificate and Tailscale information.
A Public network profile requires explicit consent with `--lan`. On the other device,
connect to the same trusted network, install the verified public CA as described
above, then open the displayed IP URL. If the IP works and the name fails,
check multicast support or local DNS. If the IP times out, check the Windows
profile, scoped firewall rule, Wi-Fi guest/client isolation and routing.
The host cannot establish whether a separate device can connect.

### Optional private access with Tailscale

Install and sign in to Tailscale separately, authorize the devices, and enable
MagicDNS and Serve for your tailnet if your administrator permits them.
Windows may require an administrator terminal for Tailscale Serve. Consult
your Tailscale administrator if the client rejects the operation.
Review tailnet access rules before enabling access. Stop XACIONA and run
`start.bat --tailscale`. After explicit consent, XACIONA creates a separate
web CA and starts a foreground TCP Serve session forwarding the tailnet port
to loopback HTTPS. It verifies the hostname resolves to this Tailscale device
and checks HTTPS through that address. No Funnel, public listener, database
forwarding or Tailscale installation is configured. Existing Serve settings
cause the launcher to stop and require separate review.

Use the displayed tailnet URL on an authorized device. Transfer only the
displayed public CA and independently verify its SHA-256 fingerprint before
trusting it. Never bypass a certificate warning. Stop XACIONA to end its
forwarding session and check Tailscale Serve status if cleanup was interrupted.
Review your tailnet policy and remove the exact XACIONA forwarding rule with
your administrator if it remains. This mode requires separate-device testing
to establish actual client access. Tailnet TCP forwarding makes requests appear
to XACIONA as loopback peers, so IP-based rate limits and audit source addresses
are shared. Restrict access using tailnet policy and application accounts.

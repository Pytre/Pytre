# Pytre

This is the official repository of Pytre.  
In French it stands for "**Pyt**hon **Re**queteur" and it's a pun. A "pitre" in french is someone being a clown, a buffoon.

Pytre is a query tool to allow users to run prepackaged SQL queries on a Microsoft SQL Server or PostgreSQL database. Users don't need to know any SQL.

As it's developed and used for French users a lot of comments or explanations are in french. Internationalization is planned but no ETA.
It's a personal project and development is slow: I am working on it when I have time, and as it's already good enough for what it is intended for it's not high priority!

I am not looking for contributions but if you have any questions I would be happy to answer them.

## Contents

- [Architecture](#architecture)
- [Queries](#queries): writing them, where they are read from
- [Download](#download): available builds and verifying a download
- [Enterprise deployment](#enterprise-deployment): MSI, zip, enterprise policy
- [Server security](#server-security): reverse proxy, sign-in throttling, client sessions, how queries are run, web administration, audit log
- [Server options](#server-options)
- [Setup from source](#setup-from-source)
- [License](#license)

## Architecture

- **Pytre_Core**: shared code (queries, settings, users, SQL drivers...).
- **Pytre_Client**: desktop application (Tkinter).
- **Pytre_Server**: HTTP server (FastAPI) executing queries on behalf of clients, with a web administration (users, servers, queries, settings) and optional SSO through OpenID Connect.

The client runs in one of two modes, detected at startup:

- **Pure client**: no settings database next to the client (typically installed on the user's computer). Queries are only run through one or more Pytre_Server instances ("remotes").
- **Hybrid**: the client sits next to a shared settings database (`Pytre.db`), either in a shared folder used by everyone or on servers publishing it through Remote Desktop Services. It connects directly to SQL servers, reads queries from a shared folder and can also use remote servers.

### Pure client or hybrid mode?

|                    | Pure client                                           | Hybrid mode                                                     |
|--------------------|-------------------------------------------------------|-----------------------------------------------------------------|
| What to run        | A Pytre server, behind an HTTPS reverse proxy         | No server: the client and its settings database in a shared folder, or published through Remote Desktop Services |
| Network access     | Workstations: HTTPS to the Pytre server only          | Workstations, or the RDS servers: the shared folder and every SQL server |
| SQL credentials    | Stay on the server                                    | In the shared database, opened by every client (shown to admins only) |
| Hidden parameters  | Computed and enforced by the server                   | Computed by the client                                          |
| Sign-in            | Password or SSO, throttled, audited                   | The Windows session account                                     |
| Administration     | Web administration                                    | Windows of the client                                           |
| Client builds      | Official releases, updating themselves unless a policy turns it off | Built from source with your own key, see [Setup from source](#setup-from-source) |

## Queries

Users run prepackaged queries: `.sql` files with a header describing them (name, description, allowed groups and servers...) and a `DECLARE` block for their parameters, which users fill in from the client. See [Writing queries](docs/queries.md) for their format.

- A hybrid client reads the queries from the shared queries folder, a server from its own one. The folder is set in the settings, from the client's settings window or the web administration: a `Queries` folder next to the application by default.
- In hybrid mode, the queries folder should contain `_version_min.json` (see `templates/`). It is used to make sure no one is using an old version when implementing new restrictions.

## Download

Windows builds are published on the [Releases](https://github.com/Pytre/Pytre/releases) page:
- client builds
    - `Pytre_Client_<version>.exe`: the client as a single portable executable
    - `Pytre_Client_<version>.zip`: the client as a folder, which starts faster
    - `Pytre_Client_<version>.msi`: the same folder as a Windows installer (stable releases only), with a policy file turning off updates and plain HTTP to remotes
- server build
    - `Pytre_Server_<version>.exe`: the server as a single portable executable (console application with no automatic updates)

The executables and the zip need no installation: run the executable, or extract the zip in a folder you can write to and run `Pytre_Client.exe` inside it. The client executable and the zip update themselves, unless an [enterprise policy](#enterprise-policy) turns updates off. As they are not signed, Windows SmartScreen may show a warning on first launch (*More info > Run anyway*). The MSI is meant for managed deployments, see [Enterprise deployment](#enterprise-deployment).

The prebuilt client only runs as a pure client: hybrid mode needs `Pytre_Core/credentials_secrets.py` with your own key, so the client has to be built from source.

Before making the server reachable from other computers, read [Server security](#server-security): it doesn't handle HTTPS itself and refuses plain HTTP from other computers unless explicitly allowed in the general settings. A reverse proxy in front of it must be set up as described there.

### Verifying a download

Official releases are built by GitHub Actions from the tagged source and are:

- **immutable**: once published, their files and their tag can't be changed, replaced or deleted;
- **attested**: for each file, GitHub signs a build provenance attestation recording the repository, the workflow and the commit it was built from. A file modified after its build, or built anywhere else, fails its verification.

The attestation proves where a file comes from and from which source code it was built, but it isn't a code signature: Windows SmartScreen may still warn about the executables.

To check a downloaded file:

- its integrity, by comparing its SHA-256 hash with the one listed in the `SHA256SUMS.txt` file of the release. In PowerShell:
  ```powershell
  Get-FileHash Pytre_Client_<version>.exe
  ```
- its origin, by verifiying its attestation with the [GitHub CLI](https://cli.github.com/): it proves the file was built from this repository by its release workflow.
  ```
  gh attestation verify Pytre_Client_<version>.exe --repo Pytre/Pytre
  ```

Every file of a release can be checked: the executables, the zip and the MSI.

## Enterprise deployment

The server is only published as a single executable: to deploy it, see [Server security](#server-security), and set `--audit-file` to have its audit events collected, see [Audit log](#audit-log).

All three formats of the client suit a managed deployment:

- `Pytre_Client_<version>.msi`: recommended, stable releases only. Installs the client folder with a policy file turning off its updates and plain HTTP to remotes
- `Pytre_Client_<version>.zip`: the same folder, to extract yourself, also published for pre-releases
- `Pytre_Client_<version>.exe`: the client as a single executable

The zip and the executable come without a policy file and update themselves: deploy them with a `Pytre.policy.json` file to control their updates and plain HTTP to remotes, see [enterprise policy](#enterprise-policy).

Releases are immutable and each one publishes `SHA256SUMS.txt`, so a file can be checked before being deployed, e.g. with `Get-FileHash <file> -Algorithm SHA256` in PowerShell.

### Installer (MSI)

- Silent install, with administrator rights: `msiexec /i Pytre_Client_<version>.msi /qn`. The client is installed for all users in `C:\Program Files\Pytre_Client`, with a Start menu shortcut.
- A newer version replaces the installed one. Installing an older version is refused.
- To go back to an older version: uninstall the client, then install the older MSI.
- To uninstall: "Installed apps" in Windows settings, or `msiexec /x Pytre_Client_<version>.msi /qn`.
- User data lives in `%LOCALAPPDATA%\Pytre` and is left untouched.
- The upgrade code `{66048ACB-7CC6-4AEE-9BC4-C0F307486C78}` stays the same across versions, for detection rules.
- It installs a `Pytre.policy.json` file turning updates off (new versions are deployed with a new MSI) and plain HTTP to remotes other than the machine itself: remotes must use `https://`.
- It doesn't install any remote: add a `Pytre.remotes.json` file next to `Pytre_Client.exe` after the install, see [Deployed remotes](#deployed-remotes).

### Folder (zip)

- Extract the zip into a folder users can't write to, such as `C:\Program Files`: a `Pytre_Client` folder will be created there. If the zip was downloaded with a browser, run `Unblock-File` on it first.
- To update: close Pytre, delete the folder, then extract the new zip. Never extract over a previous version: files it no longer uses would stay behind.
- User data lives in `%LOCALAPPDATA%\Pytre` and is left untouched.
- To detect the installed version, read the file version of `Pytre_Client.exe`: `2.0.0.400` for 2.0.0, pre-releases being lower (`2.0.0.204` for 2.0.0-beta.4).
- Add a `Pytre.policy.json` file next to `Pytre_Client.exe` to turn updates off, see [Enterprise policy](#enterprise-policy). Without it, the client checks for new versions and, as it can't replace itself in a folder users can't write to, offers to open the download page.
- Add a `Pytre.remotes.json` file next to `Pytre_Client.exe` to give users their remotes, see [Deployed remotes](#deployed-remotes).

### Enterprise policy

Put a `Pytre.policy.json` file next to the client executable:

```json
{
    "updates": "disabled",
    "plain_http_remotes": "disabled"
}
```

- Each key is optional. Values are case insensitive. Without the file, or without a key, the client behaves as `allowed` for it.
- A file that can't be read, isn't valid JSON or holds an unknown value turns `disabled` what it can't read, and a warning is logged.
- The policy only binds if users can't modify the file: install the executable and `Pytre.policy.json` in a folder users can't write to, such as `C:\Program Files\Pytre_Client`.
- Keep `Pytre.policy.json` next to the executable if the deployment recreates the folder or uses a new one for each version.

| `updates` | Behaviour |
|---|---|
| `allowed` | Checks for updates at startup by default, and on demand from the `?` menu. Users can turn off the startup check and choose the update channel in the About window |
| `disabled` | Never checks for updates: the update menu is hidden, and the About window says updates are managed by the organization instead of showing the update settings |
  
| `plain_http_remotes` | Behaviour |
|---|---|
| `allowed` | A remote can be reached over plain HTTP (`http://`) on the machine itself, on a private network address (`10.*`, `172.16.*` to `172.31.*`, `192.168.*`...), or on any address if the option is enabled in its configuration |
| `disabled` | Plain HTTP is only allowed to the machine itself (`localhost`, `127.0.0.1`, `::1`): every other remote must use `https://`, and the option of the remotes window is hidden |

With `plain_http_remotes` disabled, the passwords and tokens of the remotes never go unencrypted over the network. A remote reached over plain HTTP, on its own or through an SSO sign-in, is refused with a message asking for an `https://` address.

### Deployed remotes

Put a `Pytre.remotes.json` file next to the client executable, encoded in UTF-8, to give every user the remotes of the organization: they only have to log in. A template is available in [templates/Pytre.remotes.json](templates/Pytre.remotes.json).

```json
{
    "production": {
        "url": "https://pytre.example.com",
        "port": 443,
        "description": "Pytre",
        "auth_method": "oidc"
    }
}
```

- Each key is a name of your choice, unique in the file. `url` and `port` are required. `auth_method` is `basic` (default) or `oidc` for an SSO sign-in. `allow_unsecure_channel` is optional, see below.
- `username` is optional: without it, the user's Windows session name is used (`DOMAIN\name`). Users can change it.
- Never put a password or a token in the file: `password`, `encrypted_pwd` and `token` are ignored.
- A remote is identified by its URL and port. A remote the user already has on the same URL and port becomes a deployed one and keeps the user's username, password and session.
- The file is applied each time the remotes are loaded: at startup and when they are reloaded. The description, authentication method and `allow_unsecure_channel` follow the file; a change of authentication method signs the user out of that remote. A change of URL or port gives a new remote: users log in again.
- A remote removed from the file is removed from the users' remotes, and all deployed remotes are removed without the file.
- A file that can't be read, isn't valid JSON or holds an invalid remote is ignored as a whole, the deployed remotes are left unchanged and a warning is logged.
- In the remotes window, a deployed remote can't be deleted and only its username, password and "ask to log in at startup" option can be changed. Importing a CSV file never changes it.
- At startup, the remotes users have to log in to are offered in a single question: log in to each of them, ignore it this time, or stop asking - an option of each remote, in the remotes window.
- The [enterprise policy](#enterprise-policy) applies to them: with `plain_http_remotes` disabled, `allow_unsecure_channel` has no effect.

## Server security

### Network and reverse proxy

The server listens on `127.0.0.1` by default and doesn't handle HTTPS itself: put it behind a reverse proxy that terminates TLS (see `--forwarded-allow-ips`).

The server refuses every request not over HTTPS (HTTP 403), to the client API and to the web administration alike, except:

- the requests from the server itself (e.g. `http://127.0.0.1:8000/admin`, or through an SSH tunnel),
- `/health`, which carries no secret, for the monitoring and the health checks of the proxy,
- every request if *Allow plain HTTP* is ticked in the general settings, which can only be changed from the server itself. Passwords, tokens and query results then cross the network in clear: keep it for a test network.

The proxy must add `X-Forwarded-For` and `X-Forwarded-Proto` headers to every request. The server knows a request came over HTTPS from `X-Forwarded-Proto` only: without it, every request is refused. Without them, a proxy running on the server itself would also make every request look local: the actions reserved to the server itself, and the creation of the first admin account, would then be reachable from anywhere. Apache, Caddy and Traefik add them by default, nginx needs:

```nginx
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;
```

The proxy must also be listed in `--forwarded-allow-ips`, otherwise its headers are ignored: every request is refused as plain HTTP, and seems to come from the proxy. Failed sign-ins being counted per client address (see [Sign-in throttling](#sign-in-throttling)), 20 failed sign-ins would then block signing in for everyone.

The web administration (`/admin`) shares its port with the client API: the proxy can also restrict `/admin` to the networks admins work from.

The result batches of the queries are compressed by the server: there is no need to enable compression in the proxy for them, a proxy doesn't compress a response that already is.

### Sign-in throttling

Failed sign-ins, to the client API and to the web administration alike, are counted over the last 15 minutes. Past a threshold, sign-ins are refused (HTTP 429) without checking the password:

| Counted per | Threshold | Refused |
|---|---|---|
| account and client address | 5 | for this account, from this address |
| client address | 20 | for every account, from this address |
| account | 50 | for this account, from every address except the ones it was recently used from |

- A successful sign-in only resets the count of its account from its address: an attacker can't lock an account out from their own address, and a valid account doesn't restart the count of an address.
- An account targeted from many addresses stays usable from the addresses it signed in from, or refreshed its session from, in the last 30 days.
- At most 2 passwords are checked at once: beyond, a sign-in waits up to half a second for its turn, then is refused (HTTP 429).
- Counts are kept in memory only and lost when the server restarts.
- Every sign-in is logged with its client address, successful or not, a failure with its reason (unknown account, wrong password...), as well as each account or address reaching a threshold. See [Audit log](#audit-log).

### Client sessions

Each sign-in of a client, with a password or through SSO, starts a session: one for each computer a user signs in from. The client gets an access token for its requests, valid 30 minutes, and a refresh token to renew it.

- A refresh token is used once only: each renewal gives a new one. A refresh token presented again revokes its whole session: the client signs in again. The same token presented again within 30 seconds is accepted, for an answer lost on the network.
- Several instances of the client on one computer share the session of each remote: they use its refresh token one at a time, and each one saves the new token for the others. Running the client twice doesn't revoke the session.
- A session ends 30 days after its sign-in, or after 10 days without any renewal. For an SSO account, each renewal the identity provider confirms (at most once an hour) pushes that end back: the session lasts as long as the provider's policy allows, e.g. its sign-in frequency, and ends within the hour once the account is disabled there.
- Changing a password ends the other sessions of the account. Deleting, disabling or renaming an account ends all of them. Renaming it also interrupts its running executions, and its clients must sign in again with the new name, except through SSO.
- The page of an account in the web administration lists its active sessions, with their last use and address, and revokes one of them or all of them.
- An execution gets a token of its own, valid for that execution only. Before starting one, the client makes sure its session lasts at least 4 more hours, and signs in again otherwise.
- Sessions are kept in `Pytre_Sessions.db`, next to the settings database, which the server's account must be able to write: fingerprints of the refresh tokens only, never a token. Ended sessions are removed after 7 days. Losing the file signs every client out, it doesn't let anyone in.
- The tokens only cross the network in clear if plain HTTP is allowed in the general settings, see [Network and reverse proxy](#network-and-reverse-proxy).

### Running queries

A client never sends SQL to a server. For each execution, it only sends the server and query identifiers, picked from the lists the server gave it, the hash of its version of the query, and the parameter values. The server then:

- reads the query from its own queries folder, and checks if the user is allowed to run it on that server,
- refuses the execution if the client's version of the query differs from its own: the client has to refresh its list,
- checks the parameter names match the query and their values are valid (type, size, allowed values),
- replaces hidden parameters with the values it computes itself, unless the user is an admin,
- caps the number of executions running at once for each user and for each SQL server, and logs each execution with its parameters.

The number of executions running at once on a SQL server, all users together, is set for each server in the web administration (*Max concurrency*, 30 by default). Beyond it, an execution waits up to 10 seconds for its turn, then fails. The change applies at once to new executions, those already running end as they started.

Values are passed to the database as query parameters, except for `@!` parameters, which are written into the SQL text and only accept a value from the query's list of allowed values.

Database credentials stay on the server: a client only ever gets the identifier and description of each SQL server.

The SQL account of each server must be read-only, and only reach the databases its queries need. Connections ask for a read-only access (read-only intent on SQL Server, read-only transactions on PostgreSQL), but this doesn't prevent writing: a query can change it. Only the rights of the account do:

- SQL Server: a login mapped to a user with `db_datareader` only, in each database used, never `db_datawriter`, `db_owner` or `sysadmin`,
- PostgreSQL: a role with `CONNECT` on the database, `USAGE` on its schemas and `SELECT` on their tables, never a superuser or the owner of the tables.

### Web administration

The web administration is served at `/admin`, by the same process and on the same port as the client API. Opening the server's address in a browser redirects to it.

- Only admin users can sign in, with their password or through SSO. The first admin account can only be created from the server itself (localhost).
- Repeated failed sign-ins are throttled, see [Sign-in throttling](#sign-in-throttling).
- The CSV exports only include the passwords of the servers and the password hashes of the users when made from the server itself. Changing the host, port, instance or type of a server, or whether its certificate is checked, requires entering its password again, in its form as in a CSV import.
- A session ends after 1 hour of inactivity and after 8 hours in any case, or as soon as the user loses admin rights or changes their password.
- Queries are files in the server's queries folder: the web administration lists them, reloads them from disk, and can exempt one from the version check for a limited time.
- The page of an account lists its client sessions and revokes them, see [Client sessions](#client-sessions).
- An admin can reveal, replace or delete the master password of the settings database stored in the keyring, and re-encrypt the database with a new one, only from the server itself (e.g. `http://127.0.0.1:8000/admin`, or through an SSH tunnel): requests through a reverse proxy are refused. Each of these actions is logged as a warning.
- The general settings (queries folder, query execution logs and their folder, public base URL, plain HTTP) can also only be changed from the server itself: through a reverse proxy, the page is read-only. Each change is logged as a warning.
- SSO needs the public base URL of the server in the general settings, the address the browsers reach it at through the proxy, in `https://` unless plain HTTP is allowed. The redirect URI to register with the identity providers, `<public base URL>/login/sso/callback`, is shown under it. Without it, no provider can be used.
- Every change made in the web administration is written to the audit log, with the admin, their address and what changed, see [Audit log](#audit-log).

### Audit log

Security events are logged with who, from which address, on what, and what changed: sign-ins and changes made in the web administration. They are written to the server logs, shown in the web administration, and with `--audit-file` to a separate file, one JSON object per line, for a log collector or a SIEM agent:

```json
{"time": "2026-11-19T10:12:03.512+01:00", "level": "WARNING", "event": "user.update", "actor": "alice", "ip": "10.0.0.7", "target": "bob", "changes": {"admin": [false, true]}, "message": "User 'bob' updated by admin 'alice' from 10.0.0.7: admin false -> true"}
```

| Field | Content |
|---|---|
| `time` | Local time with its UTC offset, to the millisecond |
| `level` | `INFO` or `WARNING` |
| `event` | What happened, see below |
| `actor` | Account that did it: the admin, or the user once signed in. `null` for a failed sign-in |
| `ip` | Client address, as given by the reverse proxy (see `--forwarded-allow-ips`) |
| `target` | Account, server, SSO provider, query or attribute concerned |
| `changes` | What changed: `{"field": [before, after]}`, `before` being `null` for a creation. A password or a secret is only given as `"changed"`, never its value |
| `message` | The same event in words, as in the server logs |

| Events | Level |
|---|---|
| `client.login`, `admin.login`, `client.sso_login`, `admin.sso_login`: sign-ins to the client API and to the web administration | `INFO` |
| The same with `.failed`, with the reason in the message (unknown account, wrong password, not an administrator, refused by the identity provider...) | `INFO`, `WARNING` for a password sign-in to the web administration, an account that isn't an administrator and the unexpected SSO errors |
| `login.throttled`: an account or an address reaching a threshold, see [Sign-in throttling](#sign-in-throttling) | `INFO` for an account from one address, otherwise `WARNING` |
| `admin.logout`, `client.password_change` | `INFO` |
| `client.session.reused`: a refresh token used again, its session revoked, see [Client sessions](#client-sessions) | `WARNING` |
| `user.session.revoke`, `user.session.revoke_all`: sessions of an account revoked from the web administration | `INFO` |
| `admin.bootstrap`: creation of the first admin account | `WARNING` |
| `user.create`, `user.update`, `user.delete`, `server.*`, `sso_provider.*`: from their form, a CSV import or a change of groups (in the message, e.g. `(CSV import)`). Changing a provider's issuer or deleting it also gives a `user.update` for each account whose link changes | `INFO`. `WARNING` for a deletion, an account becoming admin, a change of the target of a server (type, host, port, instance, certificate check) and any change of an SSO provider |
| `server.update.failed`: a change of the target of a server refused without its password | `WARNING` |
| `user.import`, `server.import`: the summary of a CSV import | `INFO` |
| `user.export`, `server.export` | `WARNING` with the passwords or password hashes, otherwise `INFO` |
| `user.attribute.add`, `user.attribute.remove` | `INFO`, `WARNING` for a removal: it erases the values of every account |
| `settings.update`, `master_key.reveal`, `master_key.set`, `master_key.delete`, `master_key.db_password_change` | `WARNING` |
| `local_action.failed`: an action reserved to the server itself, refused to a remote session | `WARNING` |
| `query_catalog.reload`: the queries added, changed and removed by a reload | `INFO` |
| `query.hash_exemption`: an exemption from the version check set or cleared, with its end | `INFO` |

- A save that changes nothing isn't logged. A sign-in refused for throttling or because too many passwords are being checked isn't either, so an attack can't fill the log: only the threshold being reached is.
- The values sent by the client are cut to 200 characters. A line break can't forge an entry: it is escaped in the audit file, and the lines after the first one are indented in the server logs.
- The query executions have their own log, with their parameters, set in the general settings. The audit log doesn't repeat them.
- By default the audit file rotates at 10 MB and keeps 20 previous files: set `--audit-max-mb` and `--audit-backups` for the retention your security policy asks for, or rely on the collector keeping the events.
- The audit file holds account names and addresses: only the server's service account should be able to write to it, and only the collector or the admins to read it. Being a plain file, it can't prove it wasn't changed: send it to a collector as it is written.

## Server options

The same options apply to `Pytre_Server.exe` and `python -m Pytre_Server`, `--help` lists them.

| Option | Default | Description |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on, `0.0.0.0` for every interface. Keep the default when the reverse proxy runs on the server itself |
| `--port` | `8000` | Port to listen on |
| `--forwarded-allow-ips` | `127.0.0.1`, or `$FORWARDED_ALLOW_IPS` | Comma-separated addresses of the reverse proxies whose `X-Forwarded-*` headers are trusted. Never `*` unless the server can only be reached through the proxy |
| `--batch-size` | `5000` | Rows sent per batch of a query result |
| `--max-concurrency-per-user` | `4` | Maximum number of requests running at once for each user |
| `--log-file` | none | File the logs are written to, also used to refill the web administration logs at startup |
| `--log-max-mb` | `5` | Size of the log file before it rotates, in MB |
| `--log-backups` | `1` | Number of rotated log files kept |
| `--log-buffer-mb` | `5` | Size of the logs kept in memory for the web administration, in MB |
| `--audit-file` | none | File the audit events (sign-ins, administration changes) are written to, one JSON object per line. They are also in the logs |
| `--audit-max-mb` | `10` | Size of the audit file before it rotates, in MB |
| `--audit-backups` | `20` | Number of rotated audit files kept |

Maintenance commands, run one at a time without starting the server:

| Command | Description |
|---|---|
| `--hash-password` | Prompts for a password and prints its hash |
| `--show-master-key` | Prints the master password stored in the system keyring |
| `--set-master-key` | Prompts for a new master password and stores it in the system keyring |
| `--delete-master-key` | Deletes the master password from the system keyring |

## Setup from source

Requires Python 3.14 or later (tested with 3.14).

### Client

```
pip install -r requirements-client.txt
python -m Pytre_Client
```

- Without `Pytre.db` next to the application, the client starts as a pure client: add remotes from *Préférences > Remotes...*.
- To set up a new shared (hybrid) installation, copy `templates/credentials_secrets.py` to `Pytre_Core/` and change its key, then launch the client once with `--init-hybrid`: `Pytre.db` and `Pytre.key` (the database password, encrypted with that key) are created and the current user is given admin rights.

Then put the queries and `_version_min.json` in the queries folder, see [Queries](#queries).

User preferences, remotes, local logs and cache are stored in the local application data folder:
- on Windows: `%LOCALAPPDATA%\Pytre`,
- on Linux: `~/.local/share/Pytre` (or `$XDG_DATA_HOME/Pytre`),
- on macOS: `~/Library/Application Support/Pytre`.

### Server

```
pip install -r requirements-server.txt
python -m Pytre_Server --help
```

On first start the master password of the settings database is asked in the terminal and stored in the system keyring (see [Server options](#server-options) to manage it afterwards). The web administration is available at `/admin`; the first admin account can only be created from the server itself (localhost). Behind a reverse proxy, see [Server security](#server-security).

The result batches are compressed in zstd for the clients that support it, with the `compression.zstd` module. The builds from python.org and uv and the usual Linux distributions include it, a Python compiled without libzstd (e.g. with pyenv) doesn't: the server then warns at startup and sends the batches uncompressed.

### Building executables

```
pip install -r requirements-build.lock
pyinstaller Pytre_Client.spec                                      # single executable
pyinstaller --workpath build/onedir Pytre_Client.spec -- --onedir  # folder, used for the zip and the MSI
pyinstaller Pytre_Server.spec
```

Executables are written to `dist/`, the client folder to `dist/Pytre_Client/`: `Pytre_Client.exe` and its `_internal_<version>` folder, a new version being extracted next to the running one when the client updates itself.  
The MSI is built from that folder with WiX 7 and `Pytre_Client.wxs`, see the "Build client installer" step of `.github/workflows/build.yml`.  
`requirements-build.lock` pins the exact versions used for releases, regenerate it with `tools/requirements-update_lock.sh` after changing `requirements*.txt`.
For development, `pip install -r requirements-dev.txt` installs the client's and the server's dependencies, plus the tools to build and test.

## License

Pytre is licensed under GNU Affero General Public License 3. You can find the license text in the LICENSE file.

## Main libraries used

- Client: [psycopg2](https://github.com/psycopg/psycopg2)
- Server: [FastAPI](https://github.com/fastapi/fastapi), [uvicorn](https://github.com/encode/uvicorn), [asyncpg](https://github.com/MagicStack/asyncpg), [Jinja2](https://github.com/pallets/jinja)
- Both: [pymssql](https://github.com/pymssql/pymssql), [httpx2](https://github.com/pydantic/httpx2), [Authlib](https://github.com/authlib/authlib), [PyJWT](https://github.com/jpadilla/pyjwt), [argon2-cffi](https://github.com/hynek/argon2-cffi), [pykeepass](https://github.com/libkeepass/pykeepass), [cryptography](https://github.com/pyca/cryptography), [keyring](https://github.com/jaraco/keyring), [filelock](https://github.com/tox-dev/filelock)

## Credits

- App icon from [FlatIcon.com](https://www.flaticon.com/free-icon/buffoon_688319)

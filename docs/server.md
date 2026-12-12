# Server

Pytre_Server runs the queries on behalf of the clients and serves the web administration. How it protects sign-ins, client sessions and the queries it runs is described in [Security](security.md).

## First start

On first start the master password of the settings database is asked in the terminal and stored in the system keyring (see [Server options](#server-options) to manage it afterwards, and [Running as a service](#running-as-a-service) when there's no terminal). The web administration is available at `/admin`; the first admin account can only be created from the server itself (localhost). Behind a reverse proxy, see [Network and reverse proxy](#network-and-reverse-proxy).

The result batches are compressed in zstd for the clients that support it, with the `compression.zstd` module. The builds from python.org and uv and the usual Linux distributions include it, a Python compiled without libzstd (e.g. with pyenv) doesn't: the server then warns at startup and sends the batches uncompressed.

## Running as a service

`Pytre_Server.exe` is a console application. To start it with the machine, on Windows run it through a service wrapper (e.g. NSSM or WinSW) or a task of the Task Scheduler started at system startup, with its password stored and no time limit. On Linux, use a systemd unit.

- Run it under a dedicated account rather than SYSTEM. This account needs write access to the folder of the executable, which holds the settings database (`Pytre.db`) and the client sessions (`Pytre_Sessions.db`). It also needs read access to the queries folder, and write access to the folder of the query execution logs.
- The master password is read from the system keyring of the account running the server. Store it as this account once, before the first start, e.g. on Windows: `runas /user:DOMAIN\Pytre "C:\Pytre\Pytre_Server.exe --set-master-key"`. A server started without a stored master password, and with no terminal to ask for it in, stops and writes the reason in its logs.
- Give `--log-file` and `--audit-file` absolute paths: a relative path is relative to the working directory, which the service wrapper or the task chooses.
- Run from the sources (`python -m Pytre_Server`), the server looks for its settings database in the working directory rather than next to an executable: set it in the service (`AppDirectory` with NSSM, *Start in* for a task, `WorkingDirectory=` with systemd), otherwise the server creates a new, empty settings database there. The settings database used is written in the logs at startup.

## Network and reverse proxy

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

The proxy must also be listed in `--forwarded-allow-ips`, otherwise its headers are ignored: every request is refused as plain HTTP, and seems to come from the proxy. Failed sign-ins being counted per client address (see [Sign-in throttling](security.md#sign-in-throttling)), 20 failed sign-ins would then block signing in for everyone.

The web administration (`/admin`) shares its port with the client API: the proxy can also restrict `/admin` to the networks admins work from.

The result batches of the queries are compressed by the server: there is no need to enable compression in the proxy for them, a proxy doesn't compress a response that already is.

## Web administration

The web administration is served at `/admin`, by the same process and on the same port as the client API. Opening the server's address in a browser redirects to it.

- Only admin users can sign in, with their password or through SSO. The first admin account can only be created from the server itself (localhost).
- Repeated failed sign-ins are throttled, see [Sign-in throttling](security.md#sign-in-throttling).
- The CSV exports only include the passwords of the servers and the password hashes of the users when made from the server itself. Changing the host, port, instance or type of a server, or whether its certificate is checked, requires entering its password again, in its form as in a CSV import.
- A session ends after 1 hour of inactivity and after 8 hours in any case, or as soon as the user loses admin rights or changes their password.
- Queries are files in the server's queries folder: the web administration lists them, reloads them from disk, and can exempt one from the version check for a limited time.
- The page of an account lists its client sessions and revokes them. *Client Sessions* lists those of every account, active and revoked, and revokes the selected ones, see [Client sessions](security.md#client-sessions).
- An admin can reveal, replace or delete the master password of the settings database stored in the keyring, and re-encrypt the database with a new one, only from the server itself (e.g. `http://127.0.0.1:8000/admin`, or through an SSH tunnel): requests through a reverse proxy are refused. Each of these actions is logged as a warning.
- The general settings (queries folder, query execution logs and their folder, public base URL, plain HTTP) can also only be changed from the server itself: through a reverse proxy, the page is read-only. Each change is logged as a warning.
- SSO needs the public base URL of the server in the general settings, the address the browsers reach it at through the proxy, in `https://` unless plain HTTP is allowed. The redirect URI to register with the identity providers, `<public base URL>/login/sso/callback`, is shown under it. Without it, no provider can be used.
- Every change made in the web administration is written to the audit log, with the admin, their address and what changed, see [Audit log](security.md#audit-log).

## Server options

The same options apply to `Pytre_Server.exe` and `python -m Pytre_Server`, `--help` lists them.

| Option | Default | Description |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on, `0.0.0.0` for every interface. Keep the default when the reverse proxy runs on the server itself |
| `--port` | `8000` | Port to listen on |
| `--forwarded-allow-ips` | `127.0.0.1`, or `$FORWARDED_ALLOW_IPS` | Comma-separated addresses of the reverse proxies whose `X-Forwarded-*` headers are trusted. Never `*` unless the server can only be reached through the proxy |
| `--local-sign-in` | off | Lets the clients running on the server's machine sign in to the accounts of type `Local`, without any password, see [Local sign-in](security.md#local-sign-in) |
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

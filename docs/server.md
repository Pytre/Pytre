# Server

Pytre_Server runs the queries on behalf of the clients and serves the web administration. How it protects sign-ins, client sessions and the queries it runs is described in [Server security](server-security.md).

<p align="center"><a href="images/server_running_jobs.png"><img src="images/server_running_jobs.png" alt="The Running Jobs page of the web administration: the executions in progress and those ended in the last 15 minutes" width="700"></a></p>

More screenshots in the [README](../README.md#screenshots).

## First start

On first start the master password of the settings database is asked in the terminal and stored in the system keyring (see [Server options](#server-options) to manage it afterwards, and [Running as a service](#running-as-a-service) when there's no terminal). The web administration is available at `/admin`; the first admin account can only be created from the server itself (localhost). Behind a reverse proxy, see [Network and reverse proxy](#network-and-reverse-proxy).

The result batches are compressed in zstd for the clients that support it, with the `compression.zstd` module. The builds from python.org and uv and the usual Linux distributions include it, a Python compiled without libzstd (e.g. with pyenv) doesn't: the server then warns at startup and sends the batches uncompressed.

## Running as a service

On Windows, `Pytre_Server.exe` runs as a service with `--service`, see [On Windows](#on-windows). On Linux, use a systemd unit.

- Run it under a dedicated account rather than SYSTEM. This account needs write access to the folder of the executable, which holds the settings database (`Pytre.db`) and the client sessions (`Pytre_Sessions.db`). It also needs read access to the queries folder, and write access to the folder of the query execution logs.
- The master password is read from the system keyring of the account running the server. Store it as this account once, before the first start, e.g. on Windows: `runas /user:DOMAIN\Pytre "C:\Pytre\Pytre_Server.exe --set-master-key"`. A server started without a stored master password, and with no terminal to ask for it in, doesn't start and writes the reason in its logs.
- Give `--log-file` and `--audit-file` absolute paths. A relative path is relative to the working directory: the folder of the executable for a Windows service, the one the task or the unit chooses otherwise. Without `--log-file`, a Windows service only writes its errors, to the Event Log.
- Run from the sources (`python -m Pytre_Server`), the server looks for its settings database in the working directory rather than next to an executable: set it (*Start in* for a task, `WorkingDirectory=` with systemd), otherwise the server creates a new, empty settings database there. The settings database used is written in the logs at startup. `--service` is only for `Pytre_Server.exe`.

### On Windows

Store the master password as the account of the service (see above), then create the service in an administrator prompt. In PowerShell, type `sc.exe`: `sc` alone is another command there. Each `=` is followed by a space.

```bat
sc.exe create Pytre_Server binPath= "C:\Pytre\Pytre_Server.exe --service --port 8000 --log-file C:\Pytre\Logs\server.log" start= delayed-auto obj= DOMAIN\Pytre
sc.exe description Pytre_Server "Pytre server: runs the queries of the clients, web administration at /admin"
sc.exe failure Pytre_Server reset= 86400 actions= restart/60000
sc.exe failureflag Pytre_Server 1
```

- `binPath` holds the options of the server after `--service`, see [Server options](#server-options).
- `start= delayed-auto` starts it shortly after the machine, once the network and the domain are available.
- Enter the password of the account in *Services* (`services.msc`), *Log On* tab, rather than with `password=` in the command, which would stay in the history of the prompt. *Services* also grants the account the right to log on as a service.
- `sc.exe failure` and `sc.exe failureflag` restart the service a minute after it stopped by itself or didn't start. The count of failures is reset after a day.

Then declare the source of its events once, in an administrator Windows PowerShell (`New-EventLog` isn't in PowerShell 7). Without it, the events are still written, but the Event Viewer shows an unrelated description for each one, such as *Incorrect function*, their message only in the *Details* tab:

```powershell
New-EventLog -LogName Application -Source Pytre_Server
```

Start it with `sc.exe start Pytre_Server` or from *Services*. Started from a terminal, `--service` stops with an error: only the service manager can start it.

The service writes to the Application log, source `Pytre_Server`: its start (event 1), its stop (event 2) and every error (event 3), such as no stored master password or a port already in use. The other logs only go to `--log-file`. When it stopped on its own, `sc.exe query Pytre_Server` shows `WIN32_EXIT_CODE` `1066` and `SERVICE_EXIT_CODE` `1` if the server didn't start, `2` if it stopped after starting.

A stop gives the requests in progress 10 seconds at most to finish, then stops the queries still running.

To remove the service, stop it and run `sc.exe delete Pytre_Server`, then `Remove-EventLog -Source Pytre_Server`.

Without `--service`, a task of the Task Scheduler started at system startup, with its password stored and no time limit, can run the server too.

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

The proxy must also be listed in `--forwarded-allow-ips`, otherwise its headers are ignored: every request is refused as plain HTTP, and seems to come from the proxy. Failed sign-ins being counted per client address (see [Sign-in throttling](server-security.md#sign-in-throttling)), 20 failed sign-ins would then block signing in for everyone.

The web administration (`/admin`) shares its port with the client API: the proxy can also restrict `/admin` to the networks admins work from.

The result batches of the queries are compressed by the server: there is no need to enable compression in the proxy for them, a proxy doesn't compress a response that already is.

## Web administration

The web administration is served at `/admin`, by the same process and on the same port as the client API. Opening the server's address in a browser redirects to it.

- Only admin users can sign in, with their password or through SSO. The first admin account can only be created from the server itself (localhost).
- Repeated failed sign-ins are throttled, see [Sign-in throttling](server-security.md#sign-in-throttling).
- The CSV exports only include the passwords of the servers and the password hashes of the users when made from the server itself. Changing the host, port, instance or type of a server, or whether its certificate is checked, requires entering its password again, in its form as in a CSV import.
- A session ends after 1 hour of inactivity and after 8 hours in any case, or as soon as the user loses admin rights or changes their password.
- Queries are files in the server's queries folder: the web administration lists them, reloads them from disk, and can exempt one from the version check for a limited time.
- The page of an account lists its client sessions and revokes them. *Client Sessions* lists those of every account, active and revoked, and revokes the selected ones, see [Client sessions](server-security.md#client-sessions).
- *Running Jobs* shows the query executions in progress and those ended in the last 15 minutes, and can stop one, see [Running jobs](#running-jobs).
- An admin can reveal, replace or delete the master password of the settings database stored in the keyring, and re-encrypt the database with a new one, only from the server itself (e.g. `http://127.0.0.1:8000/admin`, or through an SSH tunnel): requests through a reverse proxy are refused. Each of these actions is logged as a warning.
- The general settings (queries folder, query execution logs and their folder, public base URL, plain HTTP) can also only be changed from the server itself: through a reverse proxy, the page is read-only. Each change is logged as a warning.
- SSO needs the public base URL of the server in the general settings, the address the browsers reach it at through the proxy, in `https://` unless plain HTTP is allowed. The redirect URI to register with the identity providers, `<public base URL>/login/sso/callback`, is shown under it. Without it, no provider can be used.
- Every change made in the web administration is written to the audit log, with the admin, their address and what changed, see [Audit log](server-security.md#audit-log).

### Running jobs

*Running Jobs*, under *Monitoring*, shows the query executions in progress and those ended in the last 15 minutes. It updates itself as they go.

- A card for each SQL server shows its slots in use against its *Max concurrency*, see [Running queries](server-security.md#running-queries): the free ones, or the executions waiting for one. Its bar turns orange from 75 %, red from 90 % or as soon as an execution waits. A server removed from the configuration stays shown, greyed, while its last executions run. Clicking a card shows the executions of that server only.
- Each execution shows its user and their display name, its server, query and start, and the address of its client. Tooltips give its parameters on its query, and the last response to its client on its address. Its duration counts the execution on the SQL server, waiting for a free slot included, then the reading of its result by the client, each detailed in a tooltip.
- An execution in progress is *Executing* on the SQL server, *Reading* by its client, *Read* or *Failed* until its client acknowledges the end, or *Stopping* while it is being closed.
- An ended execution was *Fully read*, *Failed* (its error in a tooltip), *Stopped by the client*, *Abandoned* when its client asked nothing for 2 minutes, or *Stopped by an admin*.
- The cross of an execution in progress stops it, which is written to the audit log (`job.stop`), see [Audit log](server-security.md#audit-log). Its client gets the error *Stopped by an administrator*. The reading of a result, and a query running on PostgreSQL, stop at once. A query running on SQL Server can't be interrupted: the execution stays *Stopping*, and keeps its slot, until the query ends or reaches the *Timeout* of its server, see [SQL servers](administration.md#sql-servers).

## Server options

The same options apply to `Pytre_Server.exe` and `python -m Pytre_Server`, `--help` lists them.

### Network and sign-in

| Option | Default | Description |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on, `0.0.0.0` for every interface. Keep the default when the reverse proxy runs on the server itself |
| `--port` | `8000` | Port to listen on |
| `--forwarded-allow-ips` | `127.0.0.1`, or `$FORWARDED_ALLOW_IPS` | Comma-separated addresses of the reverse proxies whose `X-Forwarded-*` headers are trusted. Never `*` unless the server can only be reached through the proxy |
| `--local-sign-in` | off | Lets the clients running on the server's machine sign in without any password, to the account named after their Windows account, see [Local sign-in](server-security.md#local-sign-in) |

### Queries

| Option | Default | Description |
|---|---|---|
| `--batch-size` | `5000` | Rows sent per batch of a query result |
| `--max-concurrency-per-user` | `4` | Maximum number of requests running at once for each user |

### Logs

| Option | Default | Description |
|---|---|---|
| `--log-file` | none | File the logs are written to, also used to refill the web administration logs at startup |
| `--log-max-mb` | `5` | Size of the log file before it rotates, in MB |
| `--log-backups` | `1` | Number of rotated log files kept |
| `--log-buffer-mb` | `5` | Size of the logs kept in memory for the web administration, in MB |

### Audit

| Option | Default | Description |
|---|---|---|
| `--audit-file` | none | File the audit events (sign-ins, administration changes) are written to, one JSON object per line. They are also in the logs |
| `--audit-max-mb` | `10` | Size of the audit file before it rotates, in MB |
| `--audit-backups` | `20` | Number of rotated audit files kept |

### Windows service

| Option | Default | Description |
|---|---|---|
| `--service` | off | Runs as a Windows service, only when started by the service manager, see [Running as a service](#running-as-a-service) |

### Maintenance commands

Run one at a time, without starting the server:

| Command | Description |
|---|---|
| `--hash-password` | Prompts for a password and prints its hash |
| `--show-master-key` | Prints the master password stored in the system keyring |
| `--set-master-key` | Prompts for a new master password and stores it in the system keyring |
| `--delete-master-key` | Deletes the master password from the system keyring |

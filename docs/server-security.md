# Server security

How the server protects sign-ins, client sessions and the queries it runs, and what it records. Its network setup is described in [Network and reverse proxy](server.md#network-and-reverse-proxy).

## Sign-in throttling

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

## Client sessions

Each sign-in of a client, with a password, through SSO or locally (see [Local sign-in](#local-sign-in)), starts a session: one for each computer a user signs in from. The client gets an access token for its requests, valid 30 minutes, and a refresh token to renew it.

- A refresh token is used once only: each renewal gives a new one. A refresh token presented again revokes its whole session: the client signs in again. The same token presented again within 30 seconds is accepted, for an answer lost on the network.
- Several instances of the client on one computer share the session of each remote: they use its refresh token one at a time, and each one saves the new token for the others. Running the client twice doesn't revoke the session.
- A session ends 30 days after its sign-in, or after 10 days without any renewal. For an SSO account, each renewal the identity provider confirms (at most once an hour) pushes that end back: the session lasts as long as the provider's policy allows, e.g. its sign-in frequency, and ends within the hour once the account is disabled there. A session opened locally isn't checked with the provider, and the account can still sign in locally, see [Local sign-in](#local-sign-in).
- Deleting, disabling or renaming an account, or changing its authentication type or its password, ends all of its sessions. Renaming it also interrupts its running executions, and its clients must sign in again with the new name, except through SSO.
- The page of an account in the web administration lists its active sessions, with their last use and address, and revokes one of them or all of them. *Client Sessions* lists the sessions of every account, the most recently used first: the active ones, and the revoked ones for 7 days with when and why, e.g. a refresh token used again. It counts the active and revoked sessions of each account, and can revoke the selected ones.
- An execution gets a token of its own, valid for that execution only. Before starting one, the client makes sure its session lasts at least 4 more hours, and signs in again otherwise.
- Sessions are kept in `Pytre_Sessions.db`, next to the settings database, which the server's account must be able to write: fingerprints of the refresh tokens only, never a token. Ended sessions are removed after 7 days. Losing the file signs every client out, it doesn't let anyone in.
- The tokens only cross the network in clear if plain HTTP is allowed in the general settings, see [Network and reverse proxy](server.md#network-and-reverse-proxy).

## Local sign-in

Users running the client on the server's machine can sign in without any password, as the account of their Windows session, as in hybrid mode. The server has to be started with `--local-sign-in`, and their accounts named after their Windows account, see [Users](administration.md#users): a `Basic` or `OIDC` account signs in this way too when it's named after a domain account, a `Local` one only this way. In the client, their remote uses the *Local* sign-in: its address is the machine itself (`http://127.0.0.1`), only its port is set.

- The client asks for a session through a local channel named after the server's port: a named pipe on Windows (`\\.\pipe\Pytre_Server_8000`), a Unix socket of the abstract namespace on Linux. The server learns the account at the other end from the system, never from the client: on Windows from the security token of the client, which only lets the server identify the account, not act on its behalf; on Linux from the user of the process connected.
- The account is named as in hybrid mode: `corp.example.com\alice` for a domain account, `alice` for an account of the machine. A domain account whose name can't be read from the domain is refused, as are groups and system accounts.
- Which account gets a session depends on the name the system gives:
  - a domain account (`corp.example.com\alice`): its account of any type, `Local`, `Basic` or `OIDC`;
  - an account of the machine itself (`alice`), and any account on Linux: only a `Local` account. A `Basic` or `OIDC` account with a plain name, such as `admin`, is refused: anyone with an account of that name on the machine could otherwise take it.
- An unknown or disabled (`None`) account is refused, with its reason in the audit log. Each user of the machine can only get a session for their own account. Local sign-ins aren't throttled: there's no password to guess.
- The session is then like the others, see [Client sessions](#client-sessions), its address being `127.0.0.1`. When it can't be renewed, the client signs in again through the channel, without asking anything. For an `OIDC` account, it isn't checked with the identity provider: the system proved who the user is. The policies of the Windows sign-in to the machine apply, not the provider's (MFA, conditional access). Disabling the Windows account, or the account in Pytre, ends the local sign-in. With Active Directory synchronized to Entra ID, disabling the account in Active Directory does both.
- The tokens of a session opened locally, and all those of a `Local` account, are only accepted from the server's machine itself, connecting directly rather than through the reverse proxy: from anywhere else they are refused, and logged as a warning. A `Local` account can't sign in with a password, nor set one.
- Other machines can't reach the channel. The server takes its name at startup and keeps it while it runs: if another process already holds it, the server doesn't start. Run the server as a service started with the machine, see [Running as a service](server.md#running-as-a-service), so that no other user of the machine can take the name while it's stopped. A fake channel would get neither a password nor a token from the clients, only the names of their accounts.
- The clients sign in locally to a server on their own machine only. In a farm of Remote Desktop Session Hosts, a server on each host isn't supported: several servers can't share the settings database and the client sessions. Publish the client as a RemoteApp from a collection of its own with a single host, running the server too, or let the users of the farm sign in to a central server with a password or through SSO.
- On Linux, the channel is only reachable within the network namespace of the server: don't start it with `PrivateNetwork=` in a systemd unit.

## Running queries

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

## Audit log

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
| `client.login`, `admin.login`, `client.sso_login`, `admin.sso_login`, `client.local_login`: sign-ins to the client API and to the web administration | `INFO` |
| The same with `.failed`, with the reason in the message (unknown account, disabled account, wrong password, not an administrator, refused by the identity provider...) | `INFO`, `WARNING` for a password sign-in to the web administration, an account that isn't an administrator and the unexpected SSO errors |
| `login.throttled`: an account or an address reaching a threshold, see [Sign-in throttling](#sign-in-throttling) | `INFO` for an account from one address, otherwise `WARNING` |
| `admin.logout` | `INFO` |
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
| `job.stop`: a query execution stopped from *Running Jobs*, with its user, query and server, see [Running jobs](server.md#running-jobs) | `INFO` |

- A save that changes nothing isn't logged. A sign-in refused for throttling or because too many passwords are being checked isn't either, so an attack can't fill the log: only the threshold being reached is.
- The values sent by the client are cut to 200 characters. A line break can't forge an entry: it is escaped in the audit file, and the lines after the first one are indented in the server logs.
- The query executions have their own log, with their parameters, set in the general settings. The audit log doesn't repeat them.
- By default the audit file rotates at 10 MB and keeps 20 previous files: set `--audit-max-mb` and `--audit-backups` for the retention your security policy asks for, or rely on the collector keeping the events.
- The audit file holds account names and addresses: only the server's service account should be able to write to it, and only the collector or the admins to read it. Being a plain file, it can't prove it wasn't changed: send it to a collector as it is written.

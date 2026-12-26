# Administration

Users and SQL servers are managed from the web administration of the server (`/admin`), or from the *Administration* menu of a hybrid client (*Users...*, *Servers...*). Each edits its own settings database: a server's, or the one a hybrid installation shares. The web administration reads changes made to its database meanwhile with *Reload*. The differences of the hybrid mode are listed at the end.

## Users

| Field | Content |
|---|---|
| Id | The account name: what users sign in with through a server, or the account of their Windows session to sign in locally and in hybrid mode |
| Display name | Shown in the lists and the logs |
| Admin | Sees every query on every server, skips the group checks, gets the hidden parameters as they are, and can open the administration |
| Auth type | `Basic`: signs in with a password. `OIDC`: signs in through SSO, see [SSO](sso.md). `Local`: signs in only without any password, from a client running on the server's machine, see [Local sign-in](server-security.md#local-sign-in); `Basic` and `OIDC` accounts can sign in that way too. `None`: can't sign in to a server |
| Password | `Basic` accounts only. Left blank on an existing account, the current one is kept |
| Groups | Which queries and servers the user is allowed, see [Who sees a query](queries.md#who-sees-a-query) |
| Restrict queries to the selected groups | Leaves the user out of the `all` group: queries without groups are no longer open to them |
| Custom attributes | Values of the attributes defined for every user, see below |

- A new account through a CSV import, without an `auth` column, can't sign in to a server until its authentication type is set.
- A `Local` account can't sign in to the web administration, which needs a password or SSO: an admin who works on the server's machine can use a `Basic` or `OIDC` account named after their Windows account, which can also be used to sign in locally with the client.
- Deleting, disabling (`None`) or renaming an account, or changing its authentication type or password, ends its client sessions, see [Client sessions](server-security.md#client-sessions).
- From the list, several users can be given or removed groups at once, or deleted.

### Custom attributes

Custom attributes are defined once for every user (*Manage attributes* in the list), then filled in on each account: a site, a cost center, a sales representative code... A query reads them with `user_info(attribute)`, usually in a hidden parameter, so that each user only gets their own data, see [Computed values](queries.md#computed-values). For a user who isn't an admin, the server computes hidden parameters itself: the value sent by the client is ignored.

Removing an attribute erases its values on every account.

### Importing and exporting users

Users are exported and imported as CSV files: `;` as delimiter, `"` as quote character, UTF-8. An exported file can be edited, then imported back. Existing users, matched by Id, are updated, new ones are created.

| Column | Required | Content |
|---|---|---|
| `id` | yes | The account name |
| `display name` | yes | Display name |
| `admin` | yes | `1` for an admin, any other value for a user |
| `groups` | yes | Its groups, separated by `;`, the whole cell quoted: `"sales;accounting"`. Empty: no group |
| every custom attribute | yes | Its value, under the name of the attribute |
| `no all group` | no | `1` to restrict queries to the selected groups, any other value not to |
| `auth` | no | `basic`, `oidc`, `local` or `none` |
| `oidc link` | no | The link to an identity provider account, as exported: `{"issuer": "...", "sub": "..."}` |
| `sso login` | no | See [SSO](sso.md) |
| `password` | no | A password in clear, hashed at import |
| `password hash` | no | A hash, as exported or given by `--hash-password` |

- A missing optional column leaves its value unchanged. An empty cell leaves `admin`, `no all group`, `auth`, `oidc link`, `sso login` and the password unchanged, and empties the other values.
- A file can't have both a `password` and a `password hash` column.
- An invalid `auth` value, or an `sso login` already used by another account, is ignored: the rest of the row is imported. A row whose number of values differs from the header is ignored, the other rows are imported.
- The password hashes are only exported from the server itself, see [Web administration](server.md#web-administration). Passwords can be imported from anywhere, as they can be set in the form.

## SQL servers

| Field | Content |
|---|---|
| Id | The identifier queries use in their `Servers` header, see [Header](queries.md#header) |
| Description | Shown to the users when they pick a server |
| Type | `SQL Server` or `PostgreSQL` |
| Login, Password | The SQL account: read-only, see [Running queries](server-security.md#running-queries) |
| Host, Port | The database server: its name or address, and its port (`1433` for a new server, whatever its type: `5432` is the usual one for PostgreSQL). A named instance of SQL Server is written `HOST\INSTANCE`, its port being found through the SQL Server Browser service (UDP 1434) |
| Database | The database to connect to |
| Server | Leave it empty. SQL Server: used instead of Host when Host is empty. PostgreSQL, from a hybrid client: the IP address of the host, skipping the name lookup |
| Server certificate | PostgreSQL only, see below |
| Charset | Encoding of the connection: `UTF-8` for SQL Server and `UTF8` for PostgreSQL by default |
| Login timeout | Seconds to wait for the connection, 60 by default |
| Timeout | Seconds a query may run, 300 by default |
| Max concurrency | Through a server: executions running at once on this SQL server, all users together, 30 by default, see [Running queries](server-security.md#running-queries) |
| Groups restriction | Only the users of these groups can use the server. None: every user |

- **Server certificate** (PostgreSQL): unchecked, the server requires an encrypted connection and checks its certificate and host name. Checked (*trusted*), it accepts the certificate without checking it, and a connection in clear if the database offers no encryption: keep it for a test server. SQL Server connections don't offer the option. A hybrid client uses the default of PostgreSQL's client library: an encrypted connection if the database offers one, without checking its certificate.
- For SQL Server through a server, the two timeouts are shared by every connection of the server process: the last SQL server connected sets them for all.
- **The address of a server can't be changed without its password**: changing its host, port, server, type or certificate option asks for the password again, in the form as in a CSV import, so that the stored password is never sent to another server. Refused in the form, the change is written to the audit log (`server.update.failed`), see [Audit log](server-security.md#audit-log); refused in an import, nothing is imported, see below.
- Through a server, a change applies at once: new executions use the new settings, running ones end as they started.
- From the list, several servers can be given or removed groups at once, or deleted.

### Importing and exporting servers

The same CSV format as the users: `;` as delimiter, `"` as quote character, UTF-8. Existing servers, matched by Id, are updated, new ones are created.

| Column | Content |
|---|---|
| `id`, `description`, `user`, `password`, `database`, `host`, `port`, `server`, `charset` | As in the form. An empty `password` keeps the current one |
| `type` | `mssql` or `postgre` |
| `login_timeout`, `timeout` | In seconds |
| `grp_authorized` | Its groups, separated by `;`, the whole cell quoted. Empty: every user |
| `max_concurrency` | Optional: missing, the value is left unchanged |
| `trust_certificate` | Optional, `true` or `false`: missing, the value is left unchanged |

- The import is all or nothing: a row whose number of values differs from the header, or that changes the host, port, server, type or certificate option of a server without its password, refuses the whole file. Nothing is imported.
- The passwords are only exported from the server itself, see [Web administration](server.md#web-administration).

## In hybrid mode

A hybrid client manages users and servers from its *Administration* menu as above, with these differences:

- A user is recognized by the account of their Windows session: `corp.example.com\alice` for a domain account (its DNS domain, then its name), the name alone for a local account. An account with that Id must exist: deleting it is the only way to take a user's access away, as the authentication type (`None` included), the password and the SSO fields are only used to sign in to a server. The users window doesn't show them, and its export has no password hashes.
- Hidden parameters are computed by the client itself, on each computer: unlike a server, it can't keep a user from changing them.
- The settings database is opened by every client: admins see the passwords of the SQL servers in the servers window, and export them with the servers. Changing the host of a server doesn't ask for its password again, except through a CSV import.
- *Max concurrency* and *Server certificate* aren't used. For PostgreSQL, *Server* is the IP address of the host.
- Changes aren't written to an audit log, and there are no client sessions.

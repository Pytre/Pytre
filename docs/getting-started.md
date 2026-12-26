# Getting started

The steps to set up Pytre, in order, each one linking to its details. Pick the mode first, see [Pure client or hybrid mode?](../README.md#pure-client-or-hybrid-mode): with a server, the recommended one, or hybrid, without any.

## With a server

1. **Install the server.** Download `Pytre_Server_<version>.exe` from the [releases](https://github.com/Pytre/Pytre/releases), or set it up from source, see [Setup from source](../README.md#setup-from-source). Put it in its own folder: its settings database, `Pytre.db`, is created next to it.
2. **Start it once from a terminal.** It asks for the master password of the settings database, stored in the system keyring: a random one (printed, keep it safe) or yours. See [First start](server.md#first-start).
3. **Create the first admin account**, from the server itself: open `http://127.0.0.1:8000/admin` in a browser on the server. See [Web administration](server.md#web-administration).
4. **Fill in the general settings**: the queries folder, the query execution logs, and the public base URL if you plan to use SSO. See [Web administration](server.md#web-administration).
5. **Declare the SQL servers**, each with a read-only SQL account. See [SQL servers](administration.md#sql-servers) and [Running queries](server-security.md#running-queries).
6. **Create the users and their groups**, from the web administration or a CSV import, with their custom attributes if queries need them. See [Users](administration.md#users).
7. **Add the queries** to the queries folder, then reload them from the web administration. See [Queries](queries.md).
8. **Put a reverse proxy in front of the server**, terminating HTTPS, and start the server with the options of your deployment: `--forwarded-allow-ips`, `--log-file`, `--audit-file`... See [Network and reverse proxy](server.md#network-and-reverse-proxy) and [Server options](server.md#server-options).
9. **Set up SSO**, optionally: register Pytre with the identity provider, add it as a provider, set the accounts to `OIDC`. See [SSO](sso.md).
10. **Allow the local sign-in**, optionally, for the users running the client on the server's machine: start the server with `--local-sign-in` and name their accounts after their Windows account, of type `Local` to allow only this sign-in. Their remote, `"auth_method": "local"` in `Pytre.remotes.json`, signs them in without any password. See [Local sign-in](server-security.md#local-sign-in).
11. **Deploy the client** to the workstations: the MSI, or the zip with a policy file, and a `Pytre.remotes.json` file giving them the server. See [Enterprise deployment](deployment.md).
12. **Check from a workstation**: sign in, run a query, then find the session in *Client Sessions* and the sign-in in the audit log. See [Client sessions](server-security.md#client-sessions) and [Audit log](server-security.md#audit-log).

## In hybrid mode

The prebuilt client only runs as a pure client: a hybrid installation needs a client built with your own key.

1. **Build the client** with your key: copy `templates/credentials_secrets.py` to `Pytre_Core/`, change its key, then build the executable. See [Setup from source](../README.md#setup-from-source).
2. **Create the settings database**: put the client in the shared folder, or on the Remote Desktop Services servers, and start it once with `--init-hybrid`. `Pytre.db` and `Pytre.key` are created next to it, and your Windows account becomes its first admin.
3. **Fill in the general settings** from *Administration > General settings...*: the queries folder and the query execution logs.
4. **Declare the SQL servers** from *Administration > Servers...*. See [SQL servers](administration.md#sql-servers).
5. **Create the users** from *Administration > Users...*, each one with the Id of their Windows session. See [Users](administration.md#users) and [In hybrid mode](administration.md#in-hybrid-mode).
6. **Add the queries** to the queries folder, with `_version_min.json`. See [Queries](queries.md) and [Queries folder](queries.md#queries-folder).
7. **Give the users access**: read access to the folder of the client and its database and to the queries folder, write access to the folder of the query execution logs if they are on (each client records its executions there), and the network access to every SQL server, from their workstations or the Remote Desktop Services servers.

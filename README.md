# Pytre

This is the official repository of Pytre.  
In French it stands for "**Pyt**hon **Re**queteur" and it's a pun. A "pitre" in french is someone being a clown, a buffoon.

Pytre is a query tool to allow users to run prepackaged SQL queries on a Microsoft SQL Server or PostgreSQL database. Users don't need to know any SQL.

The client is available in English and French, see [Language and formats](docs/client.md#language-and-formats).
It's a personal project and development is slow: I am working on it when I have time, and as it's already good enough for what it is intended for it's not high priority!

I am not looking for contributions but if you have any questions I would be happy to answer them.

## Screenshots

<p align="center"><a href="docs/images/client.png"><img src="docs/images/client.png" alt="The main window of the client: the queries, the parameters of the selected one and the result of its execution" width="511"></a><br><em>Client</em></p>

<p align="center"><a href="docs/images/server_running_jobs.png"><img src="docs/images/server_running_jobs.png" alt="The Running Jobs page of the web administration: the executions in progress and those ended in the last 15 minutes" width="700"></a><br><em>Web admin</em></p>

<details>
<summary>More screenshots</summary>

<p align="center"><a href="docs/images/server_users.png"><img src="docs/images/server_users.png" alt="The Users page of the web administration" width="700"></a><br><em>Web admin – Users</em></p>
<p align="center"><a href="docs/images/server_query_logs.png"><img src="docs/images/server_query_logs.png" alt="The Query Logs page of the web administration" width="700"></a><br><em>Web admin – Query Logs</em></p>
<p align="center"><a href="docs/images/server_client_sessions.png"><img src="docs/images/server_client_sessions.png" alt="The Client Sessions page of the web administration" width="700"></a><br><em>Web admin – Client Sessions</em></p>
<p align="center"><a href="docs/images/server_logs.png"><img src="docs/images/server_logs.png" alt="The Server Logs page of the web administration" width="700"></a><br><em>Web admin – Server Logs</em></p>

</details>

## Documentation

To set up Pytre, start with [Getting started](docs/getting-started.md): the steps in order, each one linking to its details.

- [Client](docs/client.md): main window, remotes, language and CSV formats, extraction files and logs, updates
- [Queries](docs/queries.md): writing them, their parameters, the folder they are read from
- [Enterprise deployment](docs/deployment.md): MSI, zip, enterprise policy, deployed remotes
- [Server](docs/server.md): first start, reverse proxy, web administration, options
- [Administration](docs/administration.md): users, groups and attributes, SQL servers, CSV imports
- [SSO](docs/sso.md): identity providers, linking accounts, sessions
- [Server security](docs/server-security.md): sign-in throttling, client sessions, how queries are run, audit log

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
| Sign-in            | Password, SSO, or the Windows session account on the server's machine | The Windows session account                     |
| Administration     | Web administration                                    | Windows of the client                                           |
| Client builds      | Official releases, updating themselves unless a policy turns it off | Built from source with your own key, see [Setup from source](#setup-from-source) |

## Download

Windows builds are published on the [Releases](https://github.com/Pytre/Pytre/releases) page:
- client builds
    - `Pytre_Client_<version>.exe`: the client as a single portable executable
    - `Pytre_Client_<version>.zip`: the client as a folder, which starts faster
    - `Pytre_Client_<version>.msi`: the same folder as a Windows installer (stable releases only), with a policy file turning off updates and plain HTTP to remotes
- server build
    - `Pytre_Server_<version>.exe`: the server as a single portable executable, run in a terminal or as a Windows service (see [Running as a service](docs/server.md#running-as-a-service)), with no automatic updates

The executables and the zip need no installation: run the executable, or extract the zip in a folder you can write to and run `Pytre_Client.exe` inside it. The client executable and the zip update themselves, unless an [enterprise policy](docs/deployment.md#enterprise-policy) turns updates off. As they are not signed, Windows SmartScreen may show a warning on first launch (*More info > Run anyway*). The MSI is meant for managed deployments, see [Enterprise deployment](docs/deployment.md).

The prebuilt client only runs as a pure client: hybrid mode needs `Pytre_Core/credentials_secrets.py` with your own key, so the client has to be built from source.

Before making the server reachable from other computers, read [Network and reverse proxy](docs/server.md#network-and-reverse-proxy): it doesn't handle HTTPS itself and refuses plain HTTP from other computers unless explicitly allowed in the general settings. A reverse proxy in front of it must be set up as described there.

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

## Setup from source

Requires Python 3.14 or later (tested with 3.14).

### Client

```
pip install -r requirements-client.txt
python -m Pytre_Client
```

- Without `Pytre.db` next to the application, the client starts as a pure client: add remotes from *Preferences > Remotes...*.
- To set up a new shared (hybrid) installation, copy `templates/credentials_secrets.py` to `Pytre_Core/` and change its key, then launch the client once with `--init-hybrid`: `Pytre.db` and `Pytre.key` (the database password, encrypted with that key) are created and the current user is given admin rights.

Then put the queries and `_version_min.json` in the queries folder, see [Queries folder](docs/queries.md#queries-folder).

User preferences, remotes, local logs and the cache of the extractions are stored in the local application data folder, see [User data](docs/client.md#user-data).

### Server

```
pip install -r requirements-server.txt
python -m Pytre_Server --help
```

First start, reverse proxy and options: see [Server](docs/server.md).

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

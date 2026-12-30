# Client

The desktop application users run queries with. It runs as a pure client, through one or more Pytre servers, or in [hybrid mode](../README.md#pure-client-or-hybrid-mode), next to a shared settings database.

<p align="center"><a href="images/client.png"><img src="images/client.png" alt="The main window of the client: the queries, the parameters of the selected one and the result of its execution" width="765"></a></p>

## Main window

- *Server* lists the SQL servers the user can run queries on, those reached through a remote followed by its label: `(r: <label>)`. The one selected is kept for the next start.
- The list shows the queries of that server the user is allowed to run, by code and description, see [Who sees a query](queries.md#who-sees-a-query). *Filter* (`Ctrl+F`) keeps those whose code or description contains the text typed. The ⭮ button, as *Queries > Reload*, reads the servers and the queries again.
- Selecting a query shows its parameters, each one checked once entered. The square at its right turns green when the value is valid, red when it isn't, or orange when it doesn't match the expected format, which doesn't prevent running the query, see [Pattern](queries.md#pattern). The messages area says what is wrong.
- *Execute* checks every value, then runs the query. While it runs, the same button stops it. The messages area follows the execution, then gives the number of rows extracted and its duration. The result is written to a CSV file, see [Extraction files](#extraction-files).
- *Debug* shows the command as it is sent, with the values entered.
- With *Preferences > Remember the size and position*, on by default, the window opens as it was closed.

## Remotes

A remote is a Pytre server the client runs queries through. *Preferences > Remotes...* lists them, adds, edits or deletes one, and imports or exports them as a CSV file.

- A remote has an address and a port, a label shown next to its servers in the main window, and an authentication type:
    - `Basic`: a login and a password, saved encrypted with the remote;
    - `OIDC`: signing in through the identity provider of the organization, in the browser, see [SSO](sso.md);
    - `Local`: the Windows session account, for a client on the server's own machine, see [Local sign-in](server-security.md#local-sign-in).
- *Ask to log in at startup* asks for the login and password at startup when the client has no session on the remote.
- The remotes deployed by the organization are marked *Managed*: the user only logs in, and can't delete them, see [Deployed remotes](deployment.md#deployed-remotes).
- A remote is reached over HTTPS. Plain HTTP is allowed to the machine itself and to private network addresses, or to any address with *Allow over an unsecure channel*, unless an [enterprise policy](deployment.md#enterprise-policy) turns it off.

## Language and formats

The language can be chosen in *Preferences > User settings...*: by default, it follows the language of the system. A new choice applies at the next start, and the client offers to restart.

The language also sets the formats of the interface, to type the parameters of a query and to show the dates and numbers, for instance:

| Language | Dates        | Thousands separator | Decimal separator |
|----------|--------------|---------------------|-------------------|
| English  | `2026-01-31` | `,`                 | `.`               |
| French   | `31/01/2026` | no-break space      | `,`               |

## CSV format

The CSV files of the extractions have their own format, chosen in the user settings among presets, and applied from the next extraction without restarting:

- **System**, the default: the values of the system's regional settings, those Excel follows to open a CSV file: the list separator between fields (on Linux, `;` when the decimal separator is `,`, `,` otherwise), the decimal separator and the short date, its year always on 4 digits. A value that can't be read takes the one of the preset of the regional format's language, or Standard's.
- **Standard**: `,` between fields, `.` as decimal separator and dates as `2026-01-31`, whatever the language.
- **One per language**, named in that language, with its usual separators and date format, e.g. for French `;` between fields, `,` as decimal separator and dates as `31/01/2026`.
- **Custom**: the user's own field separator, text qualifier, decimal separator and date format.

The encoding, UTF-8 with BOM by default so that Excel identifies it correctly, is set apart and applies whatever the preset. Booleans are always written `1` or `0`, and numbers without thousands separator.

The preset can also be changed from the main window: the button next to the logs one shows the code of the preset in use and shows or hides the list of the presets beside it. A preset chosen in that list is saved at once, and its values are written in the messages area.

## Extraction files

- Each extraction is written to the cache of the client, the `.temp_cache` folder of its [user data](#user-data) folder, named after the code of the query and the time it started: `<Code>_<YYYYMMDD_HHMMSS>.csv`, e.g. `PURRCPT_20261230_175138.csv`.
- Once it is written, the client offers to open it or to save a copy elsewhere.
- *Queries > Cache folder...* opens the folder of the extractions.
- The files older than *Days of cache to keep* in the user settings, 10 days by default, are deleted when the client starts.

### Extraction logs

The logs window keeps track of the extractions made: the query, its server, when it ran, how long it took, how many rows it gave and with which parameters. The logs button of the main window opens it on the selected query, *Queries > Logs...* on every query.

- It reopens the file of an extraction still in the cache, saves a copy of it or shows its folder. A cross in the last column marks an extraction whose file is no longer in the cache.
- *Stats* gives the statistics of the runs of a query.

## User settings

*Preferences > User settings...*:

| Setting | |
|---|---|
| Language | *System*, English or French, see [Language and formats](#language-and-formats) |
| CSV format, and its date format, decimal separator, field separator and text qualifier | The preset, and its values, editable with *Custom*, see [CSV format](#csv-format) |
| CSV encoding | `utf-8-sig` (UTF-8 with BOM) by default |
| Days of cache to keep | 10 by default, see [Extraction files](#extraction-files) |

## User data

User preferences, remotes, local logs and the cache of the extractions are stored in the local application data folder:
- on Windows: `%LOCALAPPDATA%\Pytre`,
- on Linux: `~/.local/share/Pytre` (or `$XDG_DATA_HOME/Pytre`),
- on macOS: `~/Library/Application Support/Pytre`.

## Updates

The client executable and the zip update themselves:

- They check for a new version at startup, and on demand from *? > Check for updates...*. A new version is offered with *Update now*, *Later* or *Skip this version*. Once downloaded, it is installed by restarting the client, or when it closes.
- The About window (*? > About Pytre...*) lets the user turn off the check at startup and choose the update channel, the least stable versions accepted: `RELEASE`, `RC`, `BETA` or `ALPHA`.
- An [enterprise policy](deployment.md#enterprise-policy) can turn updates off, as the one installed with the MSI does.

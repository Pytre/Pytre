# Enterprise deployment

The server is only published as a single executable: to deploy it, see [Server](server.md), and set `--audit-file` to have its audit events collected, see [Audit log](server-security.md#audit-log).

All three formats of the client suit a managed deployment:

- `Pytre_Client_<version>.msi`: recommended, stable releases only. Installs the client folder with a policy file turning off its updates and plain HTTP to remotes
- `Pytre_Client_<version>.zip`: the same folder, to extract yourself, also published for pre-releases
- `Pytre_Client_<version>.exe`: the client as a single executable

The zip and the executable come without a policy file and update themselves: deploy them with a `Pytre.policy.json` file to control their updates and plain HTTP to remotes, see [enterprise policy](#enterprise-policy).

Releases are immutable and each one publishes `SHA256SUMS.txt`, so a file can be checked before being deployed, e.g. with `Get-FileHash <file> -Algorithm SHA256` in PowerShell.

## Installer (MSI)

- Silent install, with administrator rights: `msiexec /i Pytre_Client_<version>.msi /qn`. The client is installed for all users in `C:\Program Files\Pytre_Client`, with a Start menu shortcut.
- A newer version replaces the installed one. Installing an older version is refused.
- To go back to an older version: uninstall the client, then install the older MSI.
- To uninstall: "Installed apps" in Windows settings, or `msiexec /x Pytre_Client_<version>.msi /qn`.
- User data lives in `%LOCALAPPDATA%\Pytre` and is left untouched.
- The upgrade code `{66048ACB-7CC6-4AEE-9BC4-C0F307486C78}` stays the same across versions, for detection rules.
- It installs a `Pytre.policy.json` file turning updates off (new versions are deployed with a new MSI) and plain HTTP to remotes other than the machine itself: remotes must use `https://`.
- It doesn't install any remote: add a `Pytre.remotes.json` file next to `Pytre_Client.exe` after the install, see [Deployed remotes](#deployed-remotes).

## Folder (zip)

- Extract the zip into a folder users can't write to, such as `C:\Program Files`: a `Pytre_Client` folder will be created there. If the zip was downloaded with a browser, run `Unblock-File` on it first.
- To update: close Pytre, delete the folder, then extract the new zip. Never extract over a previous version: files it no longer uses would stay behind.
- User data lives in `%LOCALAPPDATA%\Pytre` and is left untouched.
- To detect the installed version, read the file version of `Pytre_Client.exe`: `2.0.0.400` for 2.0.0, pre-releases being lower (`2.0.0.204` for 2.0.0-beta.4).
- Add a `Pytre.policy.json` file next to `Pytre_Client.exe` to turn updates off, see [Enterprise policy](#enterprise-policy). Without it, the client checks for new versions and, as it can't replace itself in a folder users can't write to, offers to open the download page.
- Add a `Pytre.remotes.json` file next to `Pytre_Client.exe` to give users their remotes, see [Deployed remotes](#deployed-remotes).

## Enterprise policy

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

## Deployed remotes

Put a `Pytre.remotes.json` file next to the client executable, encoded in UTF-8, to give every user the remotes of the organization: they only have to log in. A template is available in [templates/Pytre.remotes.json](../templates/Pytre.remotes.json).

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

- Each key is a name of your choice, unique in the file. `url` and `port` are required. `auth_method` is `basic` (default), `oidc` for an SSO sign-in, or `local` for a server on the user's own machine, see [Local sign-in](server-security.md#local-sign-in): its `url` and `allow_unsecure_channel` are then ignored, `http://127.0.0.1` is used. `allow_unsecure_channel` is optional, see below.
- `username` is optional: without it, the account of the user's Windows session is used (`corp.example.com\alice`, or `alice` for an account of the machine). Users can change it for a `basic` remote only: with `oidc` or `local`, the server tells who the user is.
- Never put a password or a token in the file: `password`, `encrypted_pwd` and `token` are ignored.
- A remote is identified by its URL and port. A remote the user already has on the same URL and port becomes a deployed one and keeps the user's username, password and session.
- The file is applied each time the remotes are loaded: at startup and when they are reloaded. The description, authentication method and `allow_unsecure_channel` follow the file; a change of authentication method signs the user out of that remote. A change of URL or port gives a new remote: users log in again.
- A remote removed from the file is removed from the users' remotes, and all deployed remotes are removed without the file.
- A file that can't be read, isn't valid JSON or holds an invalid remote is ignored as a whole, the deployed remotes are left unchanged and a warning is logged.
- In the remotes window, a deployed remote can't be deleted and only its username, password and "ask to log in at startup" option can be changed. Importing a CSV file never changes it.
- At startup, the remotes users have to log in to are offered in a single question: log in to each of them, ignore it this time, or stop asking - an option of each remote, in the remotes window.
- The [enterprise policy](#enterprise-policy) applies to them: with `plain_http_remotes` disabled, `allow_unsecure_channel` has no effect.

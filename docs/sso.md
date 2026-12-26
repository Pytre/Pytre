# SSO

Users can sign in through an identity provider supporting OpenID Connect (Microsoft Entra ID, Keycloak, Okta...), to the web administration and to the client. The server confirms who they are with the provider, then gives them its own session, as after a password sign-in: the client never talks to the provider itself.

## Requirements

- The public base URL of the server is set in the general settings: the address the browsers reach it at, through the reverse proxy, in `https://` unless plain HTTP is allowed. Without it, no provider can be used. See [Web administration](server.md#web-administration).
- The server can reach the provider: its discovery document (`<issuer>/.well-known/openid-configuration`), its token endpoint and its keys.

## Registering Pytre with the identity provider

At the provider, register Pytre as a web application (a confidential client, with a secret):

- **Redirect URI**: `<public base URL>/login/sso/callback`, shown under the public base URL in the general settings and in the form of each provider. It is the only one, for the web administration and the client alike.
- **Scopes**: `openid`, and the one carrying the username claim: `profile` for `preferred_username`, `email` for `email`. Pytre adds `offline_access`, to check later that the account is still active: the provider must allow it.
- Note the **issuer**, the **client id** and the **client secret**.

For Microsoft Entra ID: an app registration of type *Web*, the issuer being `https://login.microsoftonline.com/<tenant id>/v2.0`, a client secret from *Certificates & secrets*. The default scopes, `openid profile`, give `preferred_username`, usually the user principal name (`alice@example.com`).

## Adding the provider

In the web administration, *SSO providers*, then *New provider*:

| Field | Content |
|---|---|
| Label | Shown on the sign-in button of the web administration: *Sign in with \<label\>* |
| Enabled | A disabled provider can't be used |
| Issuer | The issuer URL, exactly as the provider announces it |
| Client id, Client secret | From the registration. Left blank on an existing provider, the current secret is kept |
| Scopes | Space-separated, `openid profile` by default |
| Username claim | The claim matched against the SSO login of the accounts at their first SSO sign-in, `preferred_username` by default |

A provider is *usable* once enabled, with its issuer, client id and secret. The web administration offers a button for each usable provider. The client needs exactly one: with several, its SSO sign-in is refused.

## Linking accounts

An account signs in through SSO when its authentication type is `OIDC`, see [Users](administration.md#users):

- **SSO login**: the value of the username claim expected at its first SSO sign-in, its Id by default. Case is ignored.
- **Provider**: *Any*, or a given provider. Two accounts can't share an SSO login on the same provider, nor if one of them is set to *Any*.

At the first SSO sign-in, the server looks for the `OIDC` account whose SSO login is the value of the username claim, on that provider or *Any*. It then links the account to the account of the provider (its issuer and `sub`): from then on, it is found by that link alone, and the claim isn't read anymore. A change of name at the provider doesn't affect it.

- The form of an account shows whether it is *Linked* or *Not linked yet*. Unlinking it keeps its provider: the next SSO sign-in links it again through its SSO login. Its client sessions end at their next renewal, within 30 minutes.
- The username claim only matters at the first sign-in, but then decides who gets the account: choose a claim users can't set themselves, e.g. not an email address they can change at the provider.
- A claim missing from the ID token is read from the provider's UserInfo endpoint.
- In a CSV import, the columns `auth`, `sso login` and `oidc link` set them, see [Importing and exporting users](administration.md#importing-and-exporting-users). An `oidc link` with an empty `sub`, `{"issuer": "...", "sub": ""}`, sets the provider of an account without linking it.

## Signing in

- **Web administration**: the sign-in page shows a button for each usable provider. Only admins can sign in, see [Web administration](server.md#web-administration).
- **Client**: the remote uses the SSO authentication method, set in the remotes window, or with `"auth_method": "oidc"` in [deployed remotes](deployment.md#deployed-remotes). Signing in opens the browser on the server, which sends it to the provider. Once signed in, the browser goes back to the client, waiting for it on the computer itself (`127.0.0.1`), for 3 minutes at most. The client then has a session as with a password, and the browser only opens again when it can't be renewed.

## While a session lasts

At most once an hour, when the client renews its session, the server asks the provider again whether the account is still active, with the provider's own refresh token (`offline_access`):

- confirmed, the session is pushed back: it lasts as long as the provider's policy allows, see [Client sessions](server-security.md#client-sessions);
- refused, e.g. an account disabled or a token revoked at the provider, the session ends: the user signs in again through the browser;
- the provider unreachable, the session goes on for up to 24 hours after the last confirmation, then ends.

A session of the web administration isn't checked again: it ends after 1 hour of inactivity and 8 hours in any case.

## Changing or deleting a provider

- **Changing its issuer** moves the links of its accounts to the new issuer, keeping their `sub`: their client sessions end at their next renewal, within 30 minutes, and they sign in again through SSO. It is refused if two accounts would then share an SSO login.
- **Disabling it** stops new sign-ins through it, and ends the client sessions of its accounts at their next check, within the hour.
- **Deleting it** removes the links of its accounts, and ends their client sessions at their next renewal: those signing in only through SSO can't sign in anymore until they are linked again, through another provider or *Any*.
- Every change of a provider is written to the audit log as a warning, see [Audit log](server-security.md#audit-log).

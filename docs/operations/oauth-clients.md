# OAuth clients

People connect Gmail, Google Calendar, Google Sheets, Slack, GitHub and Notion by signing in at the provider. For that, **each deployment registers its own OAuth client** with each provider it offers, and stores it in OpenBao at `connections/apps/<connector>` (ADR 0009 §5). Until a connector has one, starting a sign-in answers `connection_required` and names the connector.

API-key connectors (Resend, Linear, the notes example) need nothing here.

## The redirect URI

Every provider sends people back to the UI's callback page. Register exactly this address with each provider:

| Deployment | Redirect URI |
|---|---|
| Compose (local) | `http://localhost:3000/connections/callback` |
| Compose, when port 3000 on `localhost` reaches another app | `http://127.0.0.1:3000/connections/callback`, with `CONNECTIONS_REDIRECT_URI` set to it ([walkthrough §8](../walkthrough.md#8-connect-accounts-gmail-slack-github-api-keys)) |
| Helm, `evaluation` profile | `http://127.0.0.1:13000/connections/callback` |
| Helm, any production profile | `<publicUrls.ui>/connections/callback`, e.g. `https://builder.example.com/connections/callback` |

The gateway sends the same address in each sign-in (the chart sets it from `publicUrls.ui`), and a provider refuses a sign-in whose address it doesn't list. Register one client per deployment: a staging and a production install each have their own, with their own redirect URI.

## Google: Gmail, Calendar, Sheets

One Google Cloud project and one client serve all three connectors.

1. In Google Cloud Console, create a project (or choose one) for this deployment.
2. **APIs & Services → Library:** enable the Gmail API, the Google Calendar API and the Google Sheets API, for the connectors you offer.
3. **Google Auth Platform → Branding / Audience:** set up the consent screen (app name, support email), and choose its audience (below).
4. **Data access:** add the scopes of the connectors you offer.

   | Connector | Scopes | Google's class |
   |---|---|---|
   | `gmail` | `gmail.send`, `gmail.readonly`, `userinfo.email` | `gmail.readonly` is **restricted**; `gmail.send` is sensitive |
   | `google_calendar` | `calendar.events.readonly`, `calendar.events.freebusy`, `calendar.events` | sensitive |
   | `google_sheets` | `spreadsheets.readonly`, `spreadsheets` | sensitive |

5. **Clients → Create client:** type *Web application*. Add the redirect URI under *Authorised redirect URIs*. Leave *Authorised JavaScript origins* empty: the UI never calls Google from the browser.
6. Store the client ID and secret for each Google connector you offer (`gmail`, `google_calendar`, `google_sheets`): the same values under each name. See [Storing the clients](#storing-the-clients).

### Testing, Internal or verified

Google's choice of audience decides who can sign in, and for how long:

- **Internal** (a Google Workspace organisation only). Anyone in your organisation can sign in, with no verification, and sign-ins last. This is the simple choice when everyone who connects an account is in one Workspace.
- **External, Testing.** Only the test users you list (up to 100) can sign in, and each sign-in lasts **7 days**: after that, the connection fails and its owner reconnects. Fine for evaluation and development; not for real use.
- **External, In production.** Anyone with a Google account. Sensitive scopes (Calendar, Sheets, `gmail.send`) need Google's verification. **`gmail.readonly` is restricted**: on top of verification, Google requires an independent security assessment, renewed every year. Plan for weeks, and a cost, before Gmail reading is open to people outside your organisation.

If you offer Gmail to people outside one Workspace, and can't take on the assessment, offer it in Testing to a short list, or leave Gmail's email trigger and reading out: sending alone (`gmail.send`) needs verification but no assessment. That means a catalog version of the connector without `gmail.readonly`, reviewed as any catalog change is.

## Slack

1. At api.slack.com/apps, **Create New App → From scratch**, in a workspace you own.
2. **OAuth & Permissions:** add the redirect URI under *Redirect URLs*. Slack's documentation requires `https` redirect URLs. If it refuses a local `http://localhost` one, sign in through an `https` tunnel to the UI, and register that address instead.
3. Under *Bot Token Scopes*, add `chat:write`, `channels:read`, `groups:read`, `channels:history`, `groups:history`.
4. To let other workspaces install it, turn on **Manage Distribution**. Otherwise only the workspace that made it can connect.
5. **Basic Information → App Credentials:** store the client ID and client secret as `slack`.

Disconnecting deletes the token here; remove the app from the Slack workspace as well.

## GitHub

1. **Settings → Developer settings → OAuth Apps → New OAuth App** (in an organisation's settings to own it there). Not a GitHub App: the connector signs in as an OAuth App.
2. *Authorization callback URL*: the redirect URI. An OAuth App has exactly one, so each deployment has its own app.
3. Generate a client secret, and store the client ID and secret as `github`.

The connector asks for the `repo` scope. Disconnecting deletes the token here; revoke it in GitHub's *Applications* settings as well.

## Notion

1. At notion.so/my-integrations, create a **public** integration: an internal one has no sign-in.
2. Add the redirect URI. Notion has no OAuth scopes: give it only the *Read content* and *Insert content* capabilities, which is where its access is limited.
3. Store its OAuth client ID and secret as `notion`.

Revoking a Notion connection deletes it here; remove it in Notion's settings too.

## Storing the clients

### With Helm: at install

Put every client in one Kubernetes Secret, a `<connector>.client-id` key per connector and its `<connector>.client-secret`:

```bash
kubectl -n agent-builder create secret generic agent-builder-oauth-clients \
  --from-literal=gmail.client-id=1234.apps.googleusercontent.com \
  --from-file=gmail.client-secret=./google-secret.txt \
  --from-literal=google_calendar.client-id=1234.apps.googleusercontent.com \
  --from-file=google_calendar.client-secret=./google-secret.txt \
  --from-literal=slack.client-id=… --from-file=slack.client-secret=./slack-secret.txt
```

(`--from-file` keeps secrets out of shell history.) Then name it in your values:

```yaml
oauthClients:
  existingSecret: agent-builder-oauth-clients
```

Each `helm install` and `helm upgrade` runs a Job, `<release>-oauth-clients-<revision>`, that stores them all in OpenBao:
- **It checks everything before storing anything.** A key that isn't `<connector>.client-id` or its `.client-secret`, a connector that doesn't sign in with OAuth (a typo, `resend`), or an empty value: it stores nothing, fails, and its log says which.
- **A client with no `.client-secret` is public** (PKCE only).
- **To rotate a secret,** change it in the Secret and `helm upgrade`.
- **Removing a key doesn't remove the client from OpenBao.** Delete it there (`bao kv metadata delete connections/apps/<connector>`), or the connector stays signable.
- **Only this Job sees the Secret,** mounted as files, never in an environment.

Its OpenBao login is its own:
- With `openbao.auth: kubernetes`, it logs in as `openbao.kubernetes.roles.oauthClients` (default `agent-builder-oauth-clients`), bound to the ServiceAccount `<release>-oauth-clients`, with the policy `connections-apps-writer`:

  ```bash
  bao policy write connections-apps-writer deploy/openbao/connections-apps-writer.hcl
  bao write auth/kubernetes/role/agent-builder-oauth-clients \
    bound_service_account_names=agent-builder-oauth-clients \
    bound_service_account_namespaces=agent-builder audience=openbao token_ttl=10m \
    token_policies=connections-apps-writer
  ```

  The policy may write `connections/apps/*` and nothing else, and can't read a client back.
- With `openbao.auth: token`, it uses the shared token, which must be allowed to write `connections/apps/*`.

The `evaluation` profile creates the role itself when `oauthClients.existingSecret` is set.

### By hand

On Compose, or to store one client without an upgrade, an operator runs:

```bash
OPENBAO_TOKEN=<a token that may write connections/apps/*> uv run agent-connections oauth-app gmail \
  --client-id <the client ID>          # then paste the client secret when asked
```

`--public` stores a client without a secret.

## Checking it

Open **Connections** in the UI and connect the service. If the provider shows an error page instead of its sign-in:
- **`redirect_uri_mismatch`** (or Slack's and GitHub's equivalent): the redirect URI registered there isn't the one in the table above, letter for letter.
- **Google's "access blocked: app has not completed verification":** the app is External and in Testing, and the account isn't a test user.
- **Back in the UI, `connection_required`:** no client is stored for that connector. Check the Job's log (`kubectl -n agent-builder logs job/<release>-oauth-clients-<revision>`).

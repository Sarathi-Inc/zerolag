# Security policy

## Reporting a vulnerability

Please don't report security problems in public issues, pull requests or discussions.

Report them privately through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability**. Include:

- what the problem is and where (file, route or screen),
- how to reproduce it,
- what an attacker could do with it.

We aim to acknowledge a report within a few working days and will keep you updated until
it's fixed. Please give us a reasonable time to fix it before you disclose it publicly. We're
happy to credit you in the fix unless you'd rather stay anonymous.

## Supported versions

Only the latest `main` gets security fixes.

## What's in scope

- The Zerolag API (`services/`), including the model gateway, the tool gateway, accounts and
  sessions.
- The Studio web app (`apps/studio/`).
- The agent templates (`templates/`) and the packages Zerolag generates from them.
- The deployment files in this repository (`docker-compose*.yml`, `deploy/`).

Especially interesting: one account reading or changing another account's data, an agent
escaping its container or reaching provider keys, prompt injection that makes an agent act
without the approval it should need, and keys or secrets leaking into logs, errors or
generated code.

## Out of scope

- Vulnerabilities in third-party services (Composio, Browserbase, model providers): report
  those to the vendor.
- Problems that need an already-compromised server or admin account.
- Denial of service by sheer volume against a self-hosted instance.

# Security policy

## Reporting a vulnerability
Please report suspected vulnerabilities privately, using the private vulnerability reporting feature of the
repository host. Do not open a public issue. Include steps to reproduce and the affected version or commit. We
aim to acknowledge reports within a week.

## Deployment model
- **local** mode (default) has no sign-in and treats the visitor as an approver. It is meant for one person on
  one machine: every published port binds to `127.0.0.1`. Do not expose it on a network.
- **private** mode requires sign-in:
  - passwords hashed with argon2id;
  - signed HttpOnly SameSite=Lax session cookies;
  - an `Origin` check on browser mutations;
  - API keys `sk_<prefix>_<secret>` stored only as SHA-256 hashes, scoped to a workspace and optionally to a project.
  Set a strong `SENTINEL_SECRET_KEY` and serve it over HTTPS behind a reverse proxy. The API refuses to start in
  `private` or `showcase` mode with the placeholder key, or with any key shorter than 32 characters.
- **showcase** mode is read-only: every mutation is refused with 403 `read_only_showcase`.
  - Two layers enforce this: role checks in the routes, and a middleware that refuses every non-GET request
    first.
  - The only exception is the lab's form preview, which stores nothing.
  - A test covers every write route in the API schema.
  - Deployment: [docs/showcase.md](docs/showcase.md).

## Handling of data
- Model registration accepts metadata only (an external model sends its scores with each prediction). Pipelines
  that SentinelML serves are trained by its own worker code from supported estimator families. Model files,
  pickles and arbitrary training code are never accepted.
- The optional local LLM receives aggregate evidence only, never raw rows. Its output is labelled advisory and
  cannot run commands, change model state or approve a repair.
- Backups (`scripts/backup.py`) contain your data. `backups/` is gitignored; store backups accordingly.

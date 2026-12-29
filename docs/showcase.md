# Public read-only showcase

How to put a read-only SentinelML demo on a server you control. Visitors can browse the generated incidents,
diagnoses, recovery evaluations, the lab and the benchmarks. They cannot change anything.

Files:
- `infra/docker-compose.showcase.yml`: the stack;
- `infra/Caddyfile`: the HTTPS proxy;
- `.env.showcase.example`: settings;
- `scripts/showcase_seed.py`: the demo data.

Nothing here has been deployed by the project. The setup was rehearsed on one laptop with a loopback address
(see "What was tested").

## What is public and what is not
- **Exposed:** only Caddy, on ports 80 and 443. It proxies the web app.
- **Not exposed:** the API, the database and the worker publish no port.
- **API mode `showcase`.** Every visitor is an anonymous viewer, and every write is refused with 403
  `read_only_showcase`. Two layers enforce this:
  - each route checks the caller's role;
  - a middleware refuses all non-GET requests before any route runs.

  The only exception is `POST /v1/runs/preview`, which validates a lab form and stores nothing. A test goes
  through every write route in the API schema, so a route added later is covered too.
- **No worker in public mode.** Nothing can be queued, so none is needed. The header does not report it as down.
- **Secret key.** The API refuses to start in `showcase` or `private` mode with the placeholder secret key, or
  with any key shorter than 32 characters.
- **Data.** The demo data is generated once, before publishing, through the same API, worker, ingestion, scoring
  and monitoring code as user data. It contains no personal data.

## Requirements
- A Linux server with Docker and Docker Compose.
- A domain name whose DNS points at the server.
- Ports 80 and 443 reachable from the internet. Caddy needs both to obtain and renew the HTTPS certificate.

## Steps
Run these from the repository root on the server.

1. **Settings.** Copy `.env.showcase.example` to `.env.showcase`, which Git ignores.
   - Generate `POSTGRES_PASSWORD` and `SENTINEL_SECRET_KEY` with
     `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
   - Set `SHOWCASE_SITE=demo.example.org` and `SHOWCASE_ORIGIN=https://demo.example.org`.
   - Leave `SHOWCASE_BIND=127.0.0.1` for now.

2. **Seed the data.** In this step the API runs in `local` mode, where every caller is an approver, so nothing is
   published: Caddy is not started, and the API has no port.

   ```bash
   C="docker compose -f infra/docker-compose.showcase.yml --env-file .env.showcase --profile seed"
   SHOWCASE_API_MODE=local $C up -d --build db migrate api worker
   SHOWCASE_API_MODE=local $C run --rm seed      # demo_flow, then an audited label-noise replay
   $C stop worker
   ```

   The seed must end with `seed complete`. If it fails, nothing has been published. Fix the cause, or reset with
   `$C down -v`, which deletes the showcase volumes.

3. **Benchmarks (optional).** `/benchmarks` shows the suites in `SHOWCASE_RESULTS_DIR` (default `results/`, which
   Git ignores). Copy only the suites you mean to publish, and set the variable to that folder.

4. **Publish.** Set `SHOWCASE_BIND=0.0.0.0` in `.env.showcase`, then start the stack without the seed profile.
   The API restarts in `showcase` mode.

   ```bash
   docker compose -f infra/docker-compose.showcase.yml --env-file .env.showcase up -d --build
   docker compose -f infra/docker-compose.showcase.yml --env-file .env.showcase exec api printenv SENTINEL_MODE
   ```

   The second command must print `showcase`.

5. **Check from outside.** Each of these should return the status shown:

   ```bash
   curl -sI https://demo.example.org/ | head -1                              # 200
   curl -s -X POST -H "Content-Type: application/json" -d '{}' \
     https://demo.example.org/api/v1/workspaces/demo/reset                    # 403 read_only_showcase
   ```

## Operating it
- **Stop:** `docker compose -f infra/docker-compose.showcase.yml --env-file .env.showcase stop`.
- **Update to a new commit:** pull, then run step 4 again. The data persists in the `pgdata` and `artifacts`
  volumes.
- **Fresh data:** `down -v` (this deletes the showcase volumes), then steps 2 and 4.
- **Logs:** `docker compose ... logs caddy api`. The API logs method, path, status and duration, never bodies or
  headers.

## Not covered
- **No rate limiting.** Pages such as the project overview compute their numbers on request, and a determined
  visitor could load the server. Put the server behind a provider's rate limit or a CDN if that matters.
- **No monitoring or alerting** of the showcase server itself, and no automated backups of its volumes.
  `scripts/backup.py` targets the local development stack.
- **The images are built on the server** from the repository. No prebuilt images are published.

## What was tested
Rehearsed on 2026-12-29 on one Windows laptop, with `SHOWCASE_SITE=http://localhost, http://127.0.0.1` and Caddy
bound to `127.0.0.1:18080`. HTTPS and certificate issuance were therefore not exercised.
- **Seed:** `demo_flow` passed every check, and the audited replay finished.
- **Mode:** after publishing, the API ran in showcase mode; only Caddy published ports, and the worker was
  stopped.
- **Headers:** HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` and `Permissions-Policy` were
  set, and the `Server` header was removed.
- **Through the proxy:**
  - create run, reset, delete data, monitor, approve, rollback and login all returned 403 `read_only_showcase`;
  - the lab preview returned 200;
  - Playwright passed 7/7: four screen sizes, the light theme, axe and keyboard.

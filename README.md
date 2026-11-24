# Sydney Farms

Sydney Farms is a single-farm, farm-to-customer storefront. The existing React storefront remains the customer UI; its product, identity, cart, checkout, order, review, contact, and admin flows now use a separate FastAPI service and relational database.

## Architecture

- Frontend: React, TypeScript, Vite, Lucide icons.
- Backend: Python 3.11+, FastAPI, Pydantic, SQLAlchemy 2, Alembic, PyJWT, Argon2 password hashing.
- Database: PostgreSQL with psycopg 3 for normal development/production. SQLite is supported for local API tests and quick smoke checks.
- Frontend API client: `src/api.ts`; backend route and business logic: `backend/app/`.
- Payments use Razorpay Standard Checkout. The backend creates Razorpay Orders from database-calculated cart prices and only marks an order paid after signature verification plus a server-side captured-payment fetch or a valid captured webhook. Configured SMTP sends best-effort transactional order/payment, order-status, payment-failure, and admin contact/paid-order notifications.

## Project structure

```text
src/                         React storefront and typed API client
backend/app/                 FastAPI, models, auth, schemas, routes, seed script
backend/alembic/             schema migrations
backend/tests/               API and business-rule tests
backend/requirements.txt     Python dependencies
backend/.env.example         backend configuration template
```

## Run locally

### 1. PostgreSQL

Create a PostgreSQL database named `sydney_farms` and a dedicated application user. Copy `backend/.env.example` to `backend/.env`, then set `DATABASE_URL` to that database, replace the JWT secret with a random secret of at least 32 characters, and set the allowed frontend origins. Never commit `.env` or use the example credentials in a deployed environment.

### 2. Backend

From the repository root, in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
Copy-Item backend/.env.example backend/.env
# Edit backend/.env with your PostgreSQL URL and a random JWT secret.
Set-Location backend
alembic upgrade head
python -m app.seed
uvicorn app.main:app --reload
```

The seed command creates the allowed categories, sample Sydney Farms products, and development accounts. Default development emails are `admin@sydneyfarms.example.com` and `customer@sydneyfarms.example.com`. A random development password is printed once when each account is first created. You can supply `SEED_ADMIN_PASSWORD` and `SEED_CUSTOMER_PASSWORD` in your local environment before seeding to choose local-only credentials. This development seed must not be used in production.

### Initial production administrator

After configuring the production environment, applying migrations, and verifying that the target database is the intended production database, run this one-time command from `backend/`:

```powershell
python -m app.bootstrap_admin
```

The command runs only when `APP_ENV=production`. It prompts for the administrator name and email and reads the password twice through a hidden terminal prompt (minimum 12 characters); credentials are not accepted as command-line arguments or printed. It creates an administrator only when none exists, refuses to promote an existing customer account, and uses a database lock so concurrent bootstrap attempts cannot create multiple initial administrators. If an administrator already exists, it exits without changes. Do not run `python -m app.seed` in production.

For payments, enable Razorpay test mode and add the test API Key ID and Key Secret to `backend/.env` as `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`. Configure the webhook secret you choose in the Razorpay Dashboard as `RAZORPAY_WEBHOOK_SECRET`. With these settings absent, checkout returns a clear 503 configuration message and never simulates a payment. The Key ID is returned to the frontend only when starting checkout; the Key Secret and webhook secret stay on the backend.

For transactional email, set `SMTP_HOST`, `SMTP_PORT`, and `SMTP_FROM_EMAIL`. Add `SMTP_USERNAME` and `SMTP_PASSWORD` when the relay requires authentication; port 465 uses implicit TLS and other ports use STARTTLS. `SMTP_FROM_NAME` defaults to Sydney Farms. Set `ADMIN_NOTIFICATION_EMAIL` to receive paid-order and contact-message alerts. If SMTP or the admin recipient is missing, the order/contact flow continues and no email is claimed as sent. Email is queued as a FastAPI background task after the database action succeeds.

Outside development/test, startup validation requires SMTP host and sender address, and requires SMTP username/password to be supplied together when using authenticated relay access. The admin notification recipient remains optional.

API docs: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) · OpenAPI: [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json) · Liveness: `/api/health` · Readiness: `/api/ready`.

`/api/health` is a liveness endpoint and does not query PostgreSQL. `/api/ready` is a separate readiness endpoint and returns HTTP 503 if the database cannot answer a simple connectivity query. OpenAPI, Swagger, and ReDoc are enabled by default only in `development` and `test`; set `API_DOCS_ENABLED=true` to opt in explicitly or `false` to disable them in any environment.

`APP_ENV` accepts only `development`, `test`, or `production`. Production responses include HSTS, `X-Content-Type-Options`, `Referrer-Policy`, and a restrictive `Permissions-Policy`. A Content-Security-Policy is deliberately not set by the API yet: the frontend currently uses externally hosted imagery/fonts and the final payment phase must define the complete script/frame/connect source list before enforcing CSP.

Inventory quantity tracking is disabled. Product availability is based on active products and variants; cart and checkout do not compare quantities to stock. The customer site and admin panel do not display or manage stock levels. Legacy `stock` database columns remain for compatibility and are ignored by the application.

### Current Anjeer catalogue and delivery rules (development)

Fresh Anjeer is ₹200/kg and Dried Anjeer is ₹900/kg. Both are available only as whole 1 kg variants with a 1 kg minimum. A forward Alembic migration updates the existing product and 1 kg variant rows and deactivates legacy non-1 kg variants without deleting variants, carts, users, or order history. Existing cart lines using an old half-kilo variant need to be removed and re-added as 1 kg before checkout.

Delivery is ₹120 when the merchandise subtotal is ₹2,000 or less, including exactly ₹2,000; it is free only above ₹2,000. The backend computes the amount from current database prices and ignores any submitted delivery amount. The cart and checkout preview display the same threshold and totals. Serviceability remains explicit: configure verified comma-separated PINs using `FRESH_ANJEER_SERVICEABLE_PIN_CODES`, `DRIED_ANJEER_SERVICEABLE_PIN_CODES`, and `KURNOOL_CITY_PIN_CODES`. Empty lists fail closed; no PIN codes are invented. Milk and Vegetables continue to require a Kurnool city address and configured PIN.

The product images for Anjeer are local assets in `public/products/`, downloaded from the product images on the supplied [Olive Mithai dried Anjeer page](https://olivemithai.com/products/anjeer-1) and [BigBasket fresh figs page](https://www.bigbasket.com/pd/30000466/fresho-fresh-figs-250-g/). The migration points the existing product records at these local assets.

### Mobile number OTP sign-in

Email and password sign-in remains available for existing accounts. The login page also offers SMS OTP for an existing account whose phone number is on file and matches an Indian mobile number. New accounts collect a phone number, while existing records and order ownership remain unchanged. The OTP is verified by the API, stored only as an HMAC digest, expires after five minutes, is limited to five guesses, and has a one-minute resend cooldown plus an IP rate limit. Responses do not reveal whether an account exists or return an OTP.

SMS delivery uses Twilio Programmable Messaging. Configure `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, and a random `OTP_HMAC_SECRET` of at least 32 characters in the backend environment. Twilio’s India delivery requires route and sender setup; its international route may replace the sender ID, while domestic branded sender IDs require Indian DLT registration and approved message templates. See Twilio’s [India SMS guidance](https://www.twilio.com/en-us/guidelines/in/sms). Do not enable OTP until a test route is configured and verified. Existing accounts without a phone number can continue to use email and password until they add a number through an account-support process.

The five supplied review texts remain unchanged and are displayed without a sample badge per the current content decision. This display does not verify that the named people are purchasers. The five customer policy pages are drafts for review, not represented as legally approved. Contact phone and WhatsApp are listed; email remains to be supplied. The current seeded catalogue still includes products beyond Anjeer, including Milk and Vegetables, and these are restricted to Kurnool city by checkout validation. Real courier serviceability lists must be confirmed before customer orders are enabled.

### 3. Frontend

In a second terminal from the repository root:

```powershell
npm install
npm run dev
```

Development defaults to `http://127.0.0.1:8000/api`; production defaults to the same-origin `/api`. Set `VITE_API_BASE_URL` at build time only when the frontend uses a separate API origin, for example `https://api.example.com/api`. Vite variables are public and compiled into the bundle: never put backend secrets in any `VITE_*` setting.

## Database migrations and tests

The checked-in Alembic history is the schema source of truth. The backend Render
Web Service must run migrations as part of its **Start Command**, because Render
does not provide a pre-deploy command on Free web services. From the repository
root set the Render service's Root Directory to `backend`, Build Command to
`pip install -r requirements.txt`, and Start Command to:

```sh
bash start.sh
```

The startup script refuses to run unless `DATABASE_URL` points to PostgreSQL.
Render injects `PORT`. Uvicorn starts only after Alembic reaches the single
current head; a migration error therefore fails the deploy instead of starting
an API against a partial schema. The PostgreSQL Alembic environment takes a
database advisory lock so concurrent starts serialize, and Alembic's version
table makes completed revisions safe to retry. No seed command or
`create_all()` call is part of deployment. On each deploy, the command checks
for unapplied revisions and applies only those revisions. A post-migration
check logs the active database name, schema, search path, Alembic revision, and
whether `products` is visible to the API connection; it exits before Uvicorn if
the revision or table is missing.

Set the backend's existing environment variables in Render's Environment page,
including `APP_ENV=development`, `DATABASE_URL` using the Render PostgreSQL
**internal** connection string, `JWT_SECRET_KEY`, and `CORS_ORIGINS` containing
the deployed frontend origin. Do not put secrets in this README or source
control. Keep payment credentials reserved for the final payment phase; the
migration command does not set or enable them. To initialize the currently
empty development database, commit/push these changes and redeploy the backend;
the first start will apply the complete existing migration chain before the
health checks pass. Inspect deploy logs for Alembic's `Running upgrade` entries
and then confirm `/api/ready` reports the database available and `/api/products`
returns successfully.

For local development, activate the backend virtual environment, load the
backend's local `.env`, and run migrations from `backend/` before launching the
API. Example PowerShell commands from the repository root:

```powershell
python -m pip install -r backend/requirements.txt
Set-Location backend
alembic upgrade head
alembic revision --autogenerate -m "describe schema change"
```

Run `alembic upgrade head` again after creating any reviewed migration. It is
safe to rerun; it does not recreate already applied revisions.

Run backend tests from the repository root with a test-only key/database:

```powershell
$env:JWT_SECRET_KEY = "local-test-secret-at-least-32-characters-long"
$env:DATABASE_URL = "sqlite:///./test_sydney_farms.db"
python -m pytest backend/tests -q
```

The tests use an isolated SQLite database and verify registration, login, authorization, product reads, cart ownership/pricing, orders, review moderation, contact persistence, payment creation/signature verification/webhooks, transactional email templates/deduplication/failure behavior, and API docs. Payment and SMTP providers are mocked; no real payment or email is sent. The SQLite test run does not replace a PostgreSQL deployment check.

### Local PostgreSQL test verification

The normal test suite intentionally uses disposable in-memory SQLite fixtures. To run the opt-in PostgreSQL integration checks, first apply migrations to the dedicated local `sydneyfarms_test` database, then run from `backend/` so `backend/.env` is loaded:

```powershell
python -m alembic upgrade head
python -m alembic check
$env:RUN_POSTGRES_INTEGRATION = "1"
python -m pytest -q tests/test_postgres_integration.py
Remove-Item Env:RUN_POSTGRES_INTEGRATION
```

The PostgreSQL test flag is required and the integration test refuses databases other than `sydneyfarms_test`. It uses isolated UUID-tagged rows and rolls back or removes only its own test data. Do not use this test configuration against production or a shared database.

Frontend build:

```powershell
npm run build
```

## API overview

Public: `GET /api/health`, `GET /api/categories`, `GET /api/products`, `GET /api/products/{id}`, `GET /api/products/slug/{slug}`, `GET /api/products/{id}/reviews`, `POST /api/contact`.

Authentication: `GET /api/auth/csrf`, `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`. Browser auth uses a short-lived HttpOnly JWT cookie; the frontend does not store JWTs in localStorage. Mutating cookie-authenticated requests include the double-submit CSRF header. Bearer auth remains available for non-browser API clients.

Customer-authenticated: `GET/DELETE /api/cart`, `POST /api/cart/items`, `PUT/DELETE /api/cart/items/{id}`, `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/payments/create-order`, `POST /api/payments/verify`, `POST /api/payments/retry/{order_id}`, `POST /api/products/{id}/reviews`. The legacy `POST /api/orders` endpoint returns `410 Gone`; orders must enter through verified payment checkout.

The unauthenticated Razorpay webhook endpoint is `POST /api/payments/webhook`; it validates `X-Razorpay-Signature` against the raw body, uses `X-Razorpay-Event-Id` for replay-safe idempotency, and supports `payment.captured` and `payment.failed`. In Razorpay Dashboard test mode, add your public backend URL ending in `/api/payments/webhook` and subscribe to both events. For local tests, use a tunnel URL because Razorpay cannot call a private localhost address. Webhook events are stored with a unique provider event ID. The `payment_attempts` table keeps provider-order references across retries so delayed captures remain associated with the original Sydney Farms order. Failed or expired payment attempts close without changing product quantities; retry creates a new provider order.

The integration follows Razorpay's [Standard Checkout integration](https://razorpay.com/docs/server-integration/python/test-app/) and [payment security guidance](https://razorpay.com/security/checklist/): callback signatures use HMAC-SHA256 with the server-stored provider order ID, and the backend checks captured status and amount against Razorpay's Payments API before confirming.

Email delivery is recorded in `email_notifications` with a unique deduplication key per order event/contact alert. Failed SMTP sends are logged with the exception type only and do not change a paid order or contact submission. The retry job uses exponential backoff, a five-attempt maximum and permanent failure treatment for invalid recipient/SMTP 5xx errors. Schedule `python -m app.jobs.retry_emails` from `backend/` every five minutes. Review exhausted records in `email_notifications` and correct recipient/configuration issues before manual recovery; sent notifications remain deduplicated.

Contact-admin and order-status notification records are inserted in the same database transaction as the contact/status change, so a process exit before its FastAPI background task runs leaves a retryable record. Payment-related notification enqueue behavior remains unchanged and is intentionally deferred with the payment work; it still depends on the existing in-process background-task dispatch.

Admin-authenticated: dashboard, products, categories, orders/status, customers, review moderation, and contact-message management under `/api/admin/*`. All management endpoints require the admin role.

The catalogue supports search, category, price range, availability, sort order, and pagination query parameters. Sydney Farms is one farm; the supported categories are Vegetables, Fruits, and Dairy. Organic, Grains, and Farm Essentials are explicitly disallowed by schema validation and database constraints.

## Production configuration still required

- Provision PostgreSQL and run Alembic migrations against it in the target environment.
- Set strong secrets and production CORS origins; provision/rotate the admin account.
- Set Razorpay test credentials and complete test transactions, then configure production credentials, auto-capture, live webhooks, webhook delivery monitoring, and reconciliation before accepting production payments. No real Razorpay credentials were configured in this workspace, so external sandbox transactions were not run.
- Schedule `python -m app.jobs.expire_reservations` from `backend/` every minute; alert on missed runs and reconcile late captured payments. Pending payment checkouts have a configurable 15-minute expiry (`PAYMENT_RESERVATION_MINUTES`, allowed 5–60). Expiration sets payment to failed and order to cancelled; it does not change product quantities. A late provider capture is recorded as paid but leaves the order cancelled for manual reconciliation/refund.
- Configure and verify the production SMTP relay and admin notification address; schedule the five-minute email retry job and monitor exhausted notification records.
- Configure managed product-image storage and a real farm location/map as needed.
- Add deployment-specific observability, backups, TLS, and operational policies.

Browser login/register responses set a Secure (outside development), HttpOnly, SameSite=Lax session cookie with the configured JWT expiry. The frontend bootstraps a CSRF token and sends it in `X-CSRF-Token` for writes; logout clears both cookies. Use same-site frontend/API origins and explicit credentialed CORS. Bearer JWT support remains for programmatic clients. Expired cookie sessions receive 401 and the storefront returns to sign-in after protected requests.

The two one-shot maintenance commands above are designed to run from cron; no persistent worker or second scheduler is required. On a Linux host with the app installed at `/srv/sydney-farms` and its virtual environment at `/srv/sydney-farms/.venv`, install these entries with `sudo crontab -e` (adjust paths and log destinations to the deployment):

```cron
* * * * * cd /srv/sydney-farms/backend && /srv/sydney-farms/.venv/bin/python -m app.jobs.expire_reservations >> /var/log/sydney-farms-reservations.log 2>&1
*/5 * * * * cd /srv/sydney-farms/backend && /srv/sydney-farms/.venv/bin/python -m app.jobs.retry_emails >> /var/log/sydney-farms-email-retries.log 2>&1
```

Run each command once manually after deployment and confirm successful logs before installing the schedule. Ensure the cron user can read the production environment, connect to PostgreSQL, and write the configured logs. Monitor missed runs and exhausted email rows. For recovery after an outage, run both commands manually once, inspect overdue pending orders and failed/exhausted email rows, and reconcile late captured payments against Razorpay before retrying or refunding. The expiry job cancels an overdue internal order; it cannot cancel a Razorpay Checkout order already created, so a late capture remains a manual reconciliation case.

### Razorpay test-mode verification runbook

1. Use a dedicated non-production database and set `APP_ENV=development` (or a separate test environment), PostgreSQL or isolated test SQLite, and credentials copied from the Razorpay **Test Mode** dashboard only. Confirm the public key ID begins with the test-mode prefix before starting; never paste the secret into a frontend variable or command output.
2. Set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and a locally chosen `RAZORPAY_WEBHOOK_SECRET` in the backend environment. Start the backend and frontend, sign in as a test customer, add a product, and confirm the server-calculated amount in the checkout/order summary.
3. Complete one successful sandbox checkout using a current test payment method listed in Razorpay's official [test integration documentation](https://razorpay.com/docs/server-integration/python/test-app/). Confirm the backend order is paid only after verification, and inspect order/payment references, `paid_at`, and the admin Orders view.
4. Start a separate checkout and use a provider-documented failure or cancel path. Confirm it is not marked paid, the attempt remains recorded, and retry creates a valid new attempt.
5. For webhook testing, expose only the local test backend through an approved temporary HTTPS tunnel, register its `/api/payments/webhook` URL in the Razorpay Test Mode dashboard, and subscribe to `payment.captured` and `payment.failed`. Verify signature rejection for an invalid signature and safe handling of a repeated event. Remove the temporary webhook endpoint after testing. Never disable signature validation.
6. Use only a test inbox/SMTP relay if checking email. Verify notification rows and deduplication; do not interpret a missing SMTP configuration as a sent email. Run the expiry job against a controlled, expired test order and run it a second time to confirm idempotent order-state handling.

The local PostgreSQL test database is `sydneyfarms_test`; PostgreSQL integration checks are opt-in and use a fake payment gateway. Razorpay credentials and SMTP are not configured in this workspace, so no provider payment, webhook delivery, or real email was performed. Do not use this procedure against production credentials or production data.

## Production readiness checklist

Complete and verify each item in the target environment before opening the store:

- **Database:** provision PostgreSQL with a dedicated least-privilege role; set `APP_ENV=production` and `DATABASE_URL`; run `alembic upgrade head`; test a fresh restore from encrypted, scheduled backups and document recovery objectives.
- **Secrets:** generate a unique high-entropy `JWT_SECRET_KEY`; configure `JWT_ALGORITHM=HS256` and a short access-token lifetime; store/rotate database, Razorpay, SMTP, and admin credentials in the deployment secret manager. Do not use `.env.example` values. `.env`, `.env.local`, and `.env.*` files are ignored; the checked-in example is placeholders only.
- **Web and API:** deploy frontend and backend separately or behind a same-origin reverse proxy; set explicit `CORS_ORIGINS` to HTTPS frontend origins (no wildcard); configure `VITE_API_BASE_URL` only if needed; enforce HTTPS and set the production domain/DNS and certificate renewal.
- **SPA routing:** configure the frontend host/reverse proxy to serve `index.html` for client-side routes such as `/products/...`, `/cart`, and `/admin/*`; the repository does not include provider-specific hosting rules. For a separate API host, build with `VITE_API_BASE_URL=https://<api-host>/api`; otherwise route same-origin `/api` to FastAPI.
- **Payments:** configure live Razorpay key ID, secret, and webhook secret only in backend environment; set the public Razorpay Key ID through the authenticated checkout response; configure the HTTPS webhook URL `/api/payments/webhook` for captured/failed events; verify live webhook delivery, reconciliation and alerting. No sandbox or live transaction was performed in this audit.
- **Email:** configure `SMTP_HOST`, `SMTP_FROM_EMAIL` and, when needed, `SMTP_USERNAME`/`SMTP_PASSWORD`; configure `ADMIN_NOTIFICATION_EMAIL` for admin alerts; schedule the retry job and monitor failed/exhausted records. Delivery remains best effort even though production startup requires the base SMTP configuration.
- **Operations:** enable application/database monitoring, alert on failed migrations, payment/webhook errors, email failures, low disk/connection capacity; test rollback and recovery. Do not expose debug mode or API stack traces publicly.
- **Edge security:** configure deployment-level rate limits for login, registration, contact, and payment endpoints; set a restrictive Content Security Policy compatible with Razorpay Checkout, plus HSTS, `X-Content-Type-Options`, and an appropriate referrer policy.

### Audit limitations

The main API test suite uses disposable SQLite fixtures. Previously run opt-in PostgreSQL integration checks against the dedicated local `sydneyfarms_test` database predate the removal of inventory quantity enforcement and do not verify the current behavior. These checks do not establish production database readiness or exercise production data. Payment integration was not exercised with Razorpay sandbox credentials. Payment expiry and email retries require their scheduled commands to be configured and monitored in production. A provider capture after local expiration is recorded as paid while the order remains cancelled; manually reconcile/refund it. Cookie auth limits direct token access from JavaScript but does not prevent other XSS risks; keep a strict content security policy and review third-party scripts before production.

The package graph installed cleanly (`npm ls --depth=0`), but vulnerability database access was unavailable for `npm audit`, and `pip-audit` is not installed. Run both advisory scans in connected CI before release; do not infer a clean vulnerability report from this audit.


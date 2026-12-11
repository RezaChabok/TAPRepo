# TAPRepo - Target & Attack-Parameter Repository

**📄 [نسخهٔ فارسی (Persian)](README_fa.md)**


A secure, personal API toolkit for penetration testers. Built with Django REST
Framework, TAPRepo stores and categorizes vulnerable targets, suspicious
parameters, and discovered vulnerabilities during web application security
tests. It acts as your structured, queryable "second brain" — turning ad-hoc
findings into reusable intelligence.

## 🎯 Purpose

During repeated web pentests, I kept rediscovering the same vulnerable
parameters (e.g., `id`, `user_id`, `redirect`) across different targets.
TAPRepo solves this by allowing me to:

- Log targets with full infrastructure details (subdomains, IPs, CIDRs, ASNs)
- Store suspicious parameters categorized by attack type (SQLi, XSS, IDOR, etc.)
- Attach detailed vulnerability records to each target
- Later query by site, type, or parameter name for faster, more structured
  testing

Assessment data follows one hierarchy: **Workspace (client) → Engagement
(authorized test) → Targets/assets → Findings, artifacts, documents, and an
append-only activity timeline**. Target inventory stays reusable across
engagements; scope status and findings belong to a specific engagement.

## ⚙️ Tech Stack

- **Backend:** Python 3.10+; Django 5.2 on Python 3.10–3.11 and Django 6 on Python 3.12+
- **Authentication:** JWT via `djangorestframework-simplejwt` with access/refresh
  token rotation and blacklisting
- **Rate Limiting:** DRF throttling classes (customizable per view)
- **Configuration:** `python-decouple` — secrets stored in `.env`, never in code
- **Database:** SQLite as the local source of truth
- **API Docs:** DRF Browsable API
- **Dashboard:** a Persian RTL workspace interface with module lists, detail pages, and browser forms
- **VIH integration:** a central SQLite/FTS5 feed and RAG corpus, fed by a bounded daily API sync from GitHub Actions and exposed to agents over JWT APIs

The knowledge retrieval layer shares lightweight RAG primitives with VIH. See [the shared RAG core guide](docs/architecture/SHARED_RAG_CORE.md) for the adapter contract and adding another project.

For the constrained PythonAnywhere Free demo deployment, see the [Persian deployment guide](docs/deployment/PYTHONANYWHERE_FREE_FA.md). Python 3.10 is past upstream security support, so keep that host limited to public threat-intelligence data.

## 🔒 Security Features

- **JWT access tokens** expire after **30 minutes**; refresh tokens after
  **1 day** with automatic rotation and blacklisting
- **All endpoints** require authentication (`IsAuthenticated`)
- **Token endpoint** is rate-limited to prevent brute-force attacks
- **Secret keys and credentials** are managed via environment variables
  (`.env`) using `python-decouple` — never committed to version control
- **Throttling** can be applied per-viewset for fine-grained rate control

## 📦 Installation & Setup

```bash
git clone https://github.com/RezaChabok/TAPRepo.git
cd TAPRepo
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
python -m pip install .
```

`requirements.txt` contains the base/API dependencies; installing TAPRepo from `pyproject.toml` also installs the pinned shared RAG core. The optional `requests` client is not installed unless you select the `legacy-http` extra below.

### Environment Variables

Install the local CLI from the repository root:

```bash
python -m pip install .
taprepo --help
taprepo init
```

For the legacy HTTP wrappers, install the optional HTTP client as well:

```bash
python -m pip install '.[legacy-http]'
```

The local CLI uses `~/.local/share/taprepo/taprepo.sqlite3` (or `TAPREPO_DB_PATH`) and does not need the HTTP server, credentials, or network. Its first command is `taprepo init`; it refuses to initialize an existing unrecognized database. It creates private database files on supported POSIX filesystems.

For API/server mode, copy `API/.env.example` to `API/.env` and set a unique `SECRET_KEY` outside version control. The server and local CLI must point at the same database. Start with a new, absent path; `taprepo init` refuses to adopt an existing database:

```bash
export TAPREPO_DB_PATH="$HOME/.local/share/taprepo/taprepo.sqlite3"
taprepo init
```

Configure the API environment (including that same `TAPREPO_DB_PATH`) and then create a superuser/start the server from `API`:

```ini
SECRET_KEY='your-django-secret-key-here'
DEBUG=False
ALLOWED_HOSTS='127.0.0.1,localhost'
TAPREPO_DB_PATH=~/.local/share/taprepo/taprepo.sqlite3
TAPREPO_ARTIFACT_ROOT=~/.local/share/taprepo/artifacts
```

```bash
cd API
python manage.py createsuperuser
python manage.py runserver
```

For an existing database, do not point `migrate` at the only copy; follow `docs/architecture/MIGRATION.md`.

## 🔐 Authentication

The API uses JWT for agent access. Human dashboard access uses a Django login
session at `/dashboard/login/`; open the dashboard at `/dashboard/`. Module
cards and records open dashboard pages for browsing and editing assessment
data. The programmatic OpenAPI schema is at `/api/schema/`. Obtain an API access token:

```
POST /api/token/
{
    "username": "your_username",
    "password": "your_password"
}
```

The response contains two tokens:

```json
{
    "access": "eyJ...",
    "refresh": "eyJ..."
}
```

Include the access token in all subsequent requests:

```
Authorization: Bearer <access_token>
```

When the access token expires (30 min), use the refresh token:

```
POST /api/token/refresh/
{
    "refresh": "eyJ..."
}
```

The old refresh token is automatically **blacklisted** and a new pair is
issued.

## 📡 API Overview

The VIH module reads a central corpus in TAPRepo's SQLite database. VIH's
GitHub Actions workflow collects the feed and sends new or changed records to
`POST /api/v1/vih/ingest/` using the dedicated `VIH_INGEST_TOKEN`; scrapers and
Telegram delivery remain in VIH. The ingest endpoint chunks and indexes text
with the shared RAG core and FTS5. For local development only, legacy
`VIH_DATABASE_URL` and `VIH_RAG_DB_PATH` read-only adapters remain available.
Agent read APIs use TAPRepo JWT authentication:

- `GET /api/v1/vih/summary/`
- `POST /api/v1/vih/ingest/` (GitHub Actions only; `X-VIH-Ingest-Token`)
- `GET /api/v1/vih/tweets/?q=idor&limit=20&offset=0`
- `GET /api/v1/vih/posts/?q=auth&limit=20&offset=0`
- `GET /api/v1/vih/rag/search/?q=authentication%20bypass&limit=5`
- `GET /api/v1/vih/agent-context/?engagement=<id>&target=<id>&q=<query>` (active, explicitly in-scope target required)
- `GET /api/v1/vih/methodology-proposals/?status=pending`
- `POST /api/v1/vih/methodology-proposals/`
- `POST /api/v1/vih/methodology-proposals/<id>/review/` (workspace admin only)
- `GET /api/v1/vih/methodology-proposals/<id>/export/` (accepted proposals only)

Agent usage is packaged as a portable Hermes skill and a standard-library client
in `integrations/hermes/skills/vih-threat-intel/` and
`integrations/agent-tools/vih_client.py`. Every proposal snapshots server-verified
VIH citations and remains pending until a workspace admin reviews it. Accepted
changes also enter the workspace Knowledge RAG as versioned notes, so future
agent contexts can retrieve them. They export as Markdown for a human to merge
into maintained methodology files.
Configure the client with a dedicated non-staff, non-superuser account that has
only the `editor` role in its workspace; keep human admin credentials out of the
agent. Rotating JWTs are cached with owner-only permissions under
`~/.cache/taprepo/` when username/password credentials are used.
See [the integration contract](docs/architecture/VIH_DASHBOARD_INTEGRATION.md)
for the sync secrets, deployment boundary, and API contract.

### Workspaces, engagements, and activity

| Method | Path | Purpose |
|---|---|---|
| GET / POST | `/api/v1/workspaces/` | List your workspaces or create one |
| GET / POST / PATCH | `/api/v1/engagements/` | Manage authorized assessments and methodology state |
| GET / POST | `/api/v1/engagement-events/` | Read or append the assessment activity timeline |
| GET / POST / PATCH | `/api/v1/engagement-targets/` | Link existing targets and record scope status |
| GET / POST / PATCH | `/api/v1/findings/` | Store engagement-scoped finding occurrences |
| GET / POST | `/api/v1/artifacts/` | Attach private files to an engagement, target, finding, or document |
| GET / POST / PATCH | `/api/v1/targets/` | Manage the reusable target and asset inventory |
| GET / POST | `/api/v1/parameters/` | Query or save attack parameters |
| GET / POST / PATCH / DELETE | `/api/v1/knowledge/documents/` | Manage revisioned scope notes, reports, and other text |
| GET | `/api/v1/knowledge/search/?q=...` | Search workspace or engagement/target-specific documents |

Select a workspace with `X-TAPRepo-Workspace: <id>` when a user belongs to
more than one. API lists are capped at 100 records per page (`limit`/`offset`).
A target link starts as `pending_review`; mark it `in_scope` and record
authorization and rules of engagement before activating the engagement.
Set its methodology key/version and active phase as well. Findings can only be
attached to a target marked in scope.

Evidence uploads are limited to 20 MiB and stored under
`TAPREPO_ARTIFACT_ROOT` with private permissions; files are downloaded through
the authenticated API, never through public media URLs. For larger files,
`POST /api/v1/artifacts/` also accepts `storage_mode: "local"` with a safe
relative `local_path`, `local_root`, `machine_label`, `size_bytes`, and
`sha256`; this stores metadata only and never uploads or serves the file. A
local agent must map `local_root` to an approved directory and resolve the
path within that root. Cloud agents receive the reference metadata, not the
local file contents. The local sync and path-safe resolver are documented in
[`LOCAL_ARTIFACT_REFERENCES.md`](docs/architecture/LOCAL_ARTIFACT_REFERENCES.md).
`taprepo backup`
creates a SQLite backup plus a `.artifacts.zip` sidecar and manifest. Keep all
three together. JSONL schema v1 refuses workspaces with engagement-scoped data
because it cannot yet preserve that structure.

### Targets

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/targets/` | List all targets (filter by `address`) |
| POST | `/targets/` | Create a target with subdomains, IPs, CIDRs, ASNs, vulnerabilities |
| PUT | `/targets/update_target/` | Add subdomains, IPs, etc. to an existing target |
| GET | `/targets/all_subdomains/` | List all subdomains across all targets |

**Example Create Target:**

```json
POST /targets/
{
  "address": "example.com",
  "name": "Example Corp",
  "behind_cdn": false,
  "subdomains": ["dev.example.com", "admin.example.com"],
  "ips": ["192.168.1.1"],
  "cidrs": ["192.168.1.0/24"],
  "asns": ["AS15169"],
  "vulnerabilities": [
    {
      "name": "SQLi in /login",
      "attack_vector": "SQL Injection",
      "description": "Blind SQL injection in username parameter",
      "cvss": "8.8",
      "write_up": "Details...",
      "report": "https://example.com/report"
    }
  ]
}
```

### Parameters

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/parameters/` | List parameters (filter by `site`, `type`, `top`) |
| POST | `/parameters/` | Store a single parameter or a batch (`params` array) |

**Query Examples:**

```
GET /parameters/?type=SQLi
GET /parameters/?site=example.com&type=XSS
GET /parameters/?top=10
```

**Example Create Batch:**

```json
POST /parameters/
{
  "site": "example.com",
  "type": "IDOR",
  "params": [
    {"name": "user_id"},
    {"name": "order_id"}
  ]
}
```

## 🖥 Local CLI and legacy HTTP wrappers

The `taprepo` CLI works directly against a local SQLite database. Example workflow:

```bash
taprepo init
WORKSPACE_ID=$(taprepo workspace create --name client-a --json | python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
taprepo target add --workspace "$WORKSPACE_ID" --address example.com --ip 192.0.2.10 --json
taprepo parameter add --workspace "$WORKSPACE_ID" --name user_id --site example.com --type IDOR
taprepo document add notes.md --workspace "$WORKSPACE_ID"
taprepo search "access control remediation" --workspace "$WORKSPACE_ID" --mode lexical --json
taprepo export --workspace "$WORKSPACE_ID" --format jsonl --output client-a.jsonl
taprepo backup --output client-a-backup.sqlite3
taprepo restore --input client-a-backup.sqlite3 --dry-run
```

Select the workspace explicitly when more than one exists. A newly initialized database includes a hidden quarantine workspace for legacy data; it is not shown as a normal workspace. `semantic` and `hybrid` search modes are currently disabled and return a clearly marked lexical fallback; no embedding or generation provider is bundled.

The executable `targets` and `parameters` scripts remain as compatibility clients for a running authenticated API. They require `TAPREPO_USER` and `TAPREPO_PASS`; no default credentials are used. `TAPREPO_URL` defaults to `http://127.0.0.1:8000`. These wrappers make HTTP requests; use `taprepo` for offline local operation.

```bash
export TAPREPO_USER="your_user"
export TAPREPO_PASS="your_password"
export TAPREPO_URL="http://127.0.0.1:8000"
./parameters --get --site example.com --type SQLi
./parameters --add --name user_id --type IDOR --site example.com
./targets --all_subdomains
./targets --address example.com
```

Use the `/api/` Django project (`cd API && python manage.py test`) for server checks. See `docs/architecture/MIGRATION.md` before applying schema migrations to existing data.

## 🧪 How I Use This In A Pentest Workflow

1. **Recon:** I find an interesting endpoint like `/api/user?id=123` on
   `example.com`.
2. **Log:** I POST to `/parameters/` with `site=example.com`, `type=IDOR`,
   and `params=["id"]`.
3. **Retrieve:** Weeks later, when testing another API, I `GET
   /parameters/?type=IDOR` and instantly have a curated list of parameter
   names to fuzz (`id`, `user_id`, `order_id`).
4. **Manage targets:** I keep all subdomains, IPs, CIDRs, ASNs, and
   vulnerabilities of a target in one place via `/targets/`.

## 👤 Author

Reza Chabok – [GitHub](https://github.com/RezaChabok)

## 📄 License

[MIT](https://choosealicense.com/licenses/mit/)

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

## ⚙️ Tech Stack

- **Backend:** Python 3.12+, Django 6.x, Django REST Framework
- **Authentication:** JWT via `djangorestframework-simplejwt` with access/refresh
  token rotation and blacklisting
- **Rate Limiting:** DRF throttling classes (customizable per view)
- **Configuration:** `python-decouple` — secrets stored in `.env`, never in code
- **Database:** SQLite as the local source of truth
- **API Docs:** DRF Browsable API

The knowledge retrieval layer shares lightweight RAG primitives with VIH. See [the shared RAG core guide](docs/architecture/SHARED_RAG_CORE.md) for the adapter contract and adding another project.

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
```

```bash
cd API
python manage.py createsuperuser
python manage.py runserver
```

For an existing database, do not point `migrate` at the only copy; follow `docs/architecture/MIGRATION.md`.

## 🔐 Authentication

TAPRepo uses JWT exclusively. Obtain an access token:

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

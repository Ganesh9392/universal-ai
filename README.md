# Meridian Execution Platform

An outcome-driven, self-hosted AI execution platform. Describe an outcome in chat and the platform proceeds as follows:

1. It writes a typed **Outcome Contract** that records what you asked for, what is missing, permissions and side-effect policy.
2. It compiles a typed **workflow** from published, versioned capabilities.
3. It checks the workflow against policy and asks for **explicit approval of exact parameters** before anything changes in an external system.
4. It runs the workflow on a persistent runtime and reports a final status backed by **verification evidence**.

One core serves three capability families and their combinations:

* **Booking:** florist orders, doctor appointments, freight pickups. These use a SANDBOX connector, labelled everywhere.
* **Extraction:** schema-driven extraction from documents (medical, logistics, invoices) with clarification for missing values.
* **Knowledge:** cited answers and version comparison over HSS chart and ESS archive collections, with abstention and access control.

All bundled data is **synthetic**.

## Quick start (one command)

Requirements: Python 3.12+ and Node.js 20+.

```bash
git clone https://github.com/Ganesh9392/universal-ai.git
cd universal-ai
start.cmd        # Windows (or double-click it)
./start.sh       # Linux / macOS
```

The first run creates the Python virtual environment, installs the backend and frontend dependencies, and creates `backend/.env`. It asks for an optional Groq API key; press Enter to skip it and use the rules engine. Later runs start straight away and reinstall dependencies only when `requirements.txt` or `package-lock.json` change. Open http://127.0.0.1:5173. On Windows the backend runs in its own window; close that window to stop it.

API keys live only in `backend/.env`, which is git-ignored, so set the key again on each machine.

## Manual start (local, no Docker)

```bash
# backend
cd backend
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt          # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m uvicorn app.main:app --port 8000
#   SQLite + local file storage + in-process worker; demo data seeded on first start

# frontend (second terminal)
cd frontend
npm install
npm run dev                                             # http://localhost:5173 (proxies /api to :8000)
```

Sign in as `admin`, `ops`, `clinician`, `archivist`, `viewer` or `globex` (second tenant). The password is `SEED_PASSWORD`, which defaults to `ChangeMe!123` for local development only. Configuration is read from the environment or `backend/.env`; see `.env.example`.

**Models.** Without model keys, interpretation, extraction and answers use a deterministic rules engine. It is labelled as such in the UI and never presented as LLM output. To use an LLM, put a key in `backend/.env` (git-ignored) and restart the backend:

* `HOSTED_LLM_API_KEY`: Groq, free key at https://console.groq.com/keys. Default model `openai/gpt-oss-120b`; used for internal and confidential data.
* `ANTHROPIC_API_KEY`: Claude, used for internal and confidential data.
* `OPENAI_COMPAT_BASE_URL` / `OPENAI_COMPAT_MODEL`: a self-hosted vLLM, the only LLM allowed for restricted data such as HSS charts.

Model output is always schema-checked and falls back to the rules engine on any failure.

## Docker Compose

```bash
cp .env.example .env     # set POSTGRES_PASSWORD, JWT_SECRET, SEED_PASSWORD
docker compose up --build                 # http://localhost:8080
docker compose --profile qdrant --profile minio up   # optional vector DB / S3
```

The services are postgres, redis, backend (which runs migrations on start), a separate worker, and the frontend (nginx). The Compose stack was validated with `docker compose config` but not run, because no Docker daemon was available during development.

## Try it

* `Book a bouquet of 20 red roses for tomorrow` → review plan → **Run plan** → answer the address question → **Approve** in the Approvals tab → verified SANDBOX booking.
* As `clinician`: `What is the latest HbA1c for patient HSS-P1001 in the HSS charts?` → cited answer. For `HSS-P1003` the platform abstains, because that patient is not on the clinician's care list.
* As `archivist`: `Compare the versions of the Riverside bridge design basis in the ESS archive`.
* As `ops`: attach `examples/logistics_extraction/shipment_request_complete.txt` and ask `Extract the shipment details, check it against our shipping policy and book the freight pickup`.
* `Translate this contract into Tamil` → capability gap report (nothing executed).

## Tests

```bash
cd backend && .venv/Scripts/python -m pytest tests -q          # 54 tests
cd backend && .venv/Scripts/python scripts/run_evaluation.py core
cd frontend && npx tsc -b && npx playwright test               # 3 browser tests (uses installed Edge)
```

## Documentation

| Doc | Contents |
|---|---|
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Components, flow, states, workers |
| [DECISIONS](docs/DECISIONS.md) | Choices made and why |
| [CAPABILITY_CONTRACTS](docs/CAPABILITY_CONTRACTS.md) | Outcome Contract, semantic types, manifests, lifecycle, adding a capability |
| [WORKFLOW_COMPILER](docs/WORKFLOW_COMPILER.md) | Compilation algorithm, IR, validation rules |
| [SECURITY](docs/SECURITY.md) | Controls, where they are tested, known gaps |
| [DATABASE](docs/DATABASE.md) | Tables, migrations, consistency rules |
| [API](docs/API.md) | Conventions and all endpoints |
| [TESTING](docs/TESTING.md) | Suites, results, what is not tested |
| [IMPLEMENTATION_PLAN](docs/IMPLEMENTATION_PLAN.md) / [IMPLEMENTATION_STATUS](docs/IMPLEMENTATION_STATUS.md) | Phases, verified vs untested, production gaps |

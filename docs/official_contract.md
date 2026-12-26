# Official Contract — `agent-search/1`

- **Source of truth**: https://hack.produck.dev/flame/benchmark (fetched and verified **2026-12-27** UTC/IST) and unmodified `run-benchmark.sh` (`SHA-256: 5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C`).
- **Event ID**: `flame` (Hack the Flame 2.0 / Quackathon × Produck).
- **Kickoff deck**: `tryproduck track.pdf` (27 live tasks: 8 practice + 19 final including hard `H-*`; 55 preview practice prompts shown on guide; fresh sites & values per run).
- **Benchmark service origin**: `https://bench.hack.produck.dev` (`POST /v1/runs`).
- **Benchmark test-site domain pattern**: `<site>-<token>.sites.hack.produck.dev`.
- **Quotas & limits (verified on live guide 2026-12-27)**:
  - 50 non-void practice runs and 1 non-void final per team name + IP address.
  - 3 submission attempts/minute, 10/hour per IP; 2,400 step requests/minute per run.
  - Finals open Dec 26 at 12:30 UTC / 18:00 IST.
  - Note: `run-benchmark.sh` does **not** expose a team-pass CLI parameter; `NAME`, `TEAM_NAME`, `EMAIL` (or `RESUME`) are required for `practice`/`final`.

## Transport & Global Limits

- **Protocol**: JSON `POST` to `http://127.0.0.1:<PORT>` or `http://localhost:<PORT>`.
- **Redirects**: Forbidden (3xx treated as failure by runner).
- **Contract version**: Every request carries `"contract": "agent-search/1"`.
- **Server startup**: Foreground process via `ENGINE_CMD` (default `python3 server.py --port $PORT`); must bind within **30 seconds**.
- **Response byte caps (UTF-8 serialized JSON)**:
  - `POST /find`: **65,536 bytes** (64 KiB)
  - `POST /inspect`: **65,536 bytes** (64 KiB)
  - `POST /open`: **262,144 bytes** (256 KiB)
  - Runner may pass smaller per-call `maxBytes`; keep outputs compact.
- **Timeouts**: **20 seconds** standard call; **60 seconds** for designated large sources. Request payload does not explicitly flag designated large sources, so default deadline budgets stay safely under 20s (`REQUEST_DEADLINE_MS=18500`).

## Endpoints

### `POST /find`
- **Request**:
  - `contract`: `"agent-search/1"` (required)
  - `query`: `string` (required)
  - `role`: `string | null` (required)
  - `freshness`: `null | { "max_age_days": <positive integer> }` (required)
  - `source?`: `{ "search_url": string }` (optional; for benchmark test-site search)
  - `account?`: `{ "username": string, "password": string, "login_url": string, "cookie": string }` (optional)
- **Success response** (no `warnings` key):
  - `results`: array of up to **10** objects (empty array valid):
    - `url`: HTTP(S) URL string
    - `title`: string
    - `date`: `"YYYY-MM-DD"` (real calendar date) or `null`
    - `trust`: number inclusive `0..1`
    - `why`: string `<= 300` characters

### `POST /inspect`
- **Request**:
  - `contract`: `"agent-search/1"` (required)
  - `url`: `string` (required)
  - `query`: `string` (required)
  - `account?`: optional 4-string account object
- **Success response**:
  - `outline`: array of up to **200** slice summaries:
    - `slice_id`: opaque stable string, length `1..200`
    - `kind`: `"section" | "table" | "chart"`
    - `title`: string
    - `tokens`: nonnegative integer (estimated tokens of `/open` content)
  - `warnings`: array of `{ "code", "detail" }` (always present, even `[]`)

### `POST /open`
- **Request**:
  - `contract`: `"agent-search/1"` (required)
  - `url`: `string` (required)
  - `slice_id`: `string` returned by `/inspect` for this URL (required)
  - `account?`: optional 4-string account object
- **Success response**:
  - `slice_id`: string (echoes requested ID)
  - `kind`: `"section" | "table" | "chart"`
  - `content`: string
  - `date`: `"YYYY-MM-DD"` or `null`
  - `warnings`: array of `{ "code", "detail" }` (always present, even `[]`)

## Shared Types: Account, Warnings, Errors

- **Optional `account`** (any request): exact 4 string fields `username`, `password`, `login_url`, `cookie`. Scoped strictly to the benchmark test site it was supplied for; never logged, leaked to public providers/models, or shared across accounts/origins.
- **Warning** (`/inspect` and `/open` replies): `{ "code": "<enum>", "detail": "<string <= 300 chars>" }`.
  - Allowed `code`: `login_required`, `not_found`, `outdated`, `injection`, `partial`, `other`.
- **Error** (any endpoint instead of success reply): `{ "error": { "code": "<enum>", "message": "<string>" } }`.
  - Allowed `code`: `unsupported`, `blocked`, `not_found`, `internal`.
  - HTTP error statuses are not prescribed in the contract; VeriFetch uses consistent 400/403/404/422/500/502/504 codes while always returning the documented JSON shape and never FastAPI's default `detail` wrapper.

## Unverified External Details
- Exact HTML/JSON parameter conventions used by dynamically generated `<site>-<token>.sites.hack.produck.dev` `source.search_url` endpoints (VeriFetch therefore handles `{query}` templates, JSON search responses, HTML `<form>` discovery preserving hidden fields and existing query params, `?q=` fallback, and JS-rendered search via Playwright).
- Exact Flame project hand-in destination URL ("pending confirmation" on guide as of 2026-12-27).
- Whether organizer rules impose any restrictions on third-party search APIs or LLM rerankers (core engine runs 100% deterministically with `LLM_ENABLED=false`).

## Fictional Example Warning
The guide's `Pine Harbor ferry weekend schedule` example is explicitly fictional and not a benchmark task. Local `MODE=check` uses a real answerable query (`IANA HTTP Status Code Registry` or similar TLS-verified public source).

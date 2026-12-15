# Clasp: local gateway for micro-apps

> **In brief.** Clasp (`pocket.clasp/v1`) is Pocket's thin local loopback
> gateway boundary. Instead of importing internal Python modules or reading
> arbitrary files on disk, official and community micro-apps talk to Pocket
> through Clasp — getting live capability discovery, strict schema validation,
> explicit workspace scoping, attribution enforcement and `pocket.error/v3`
> refusals with zero extra runtime dependencies.
>
> **Reach for it when** you want to mount a focused browser UI or local desktop
> client on top of Pocket without duplicating DSP, clock math or store
> validation. **You need** Pocket installed (`python -m pip install -e .`) and
> at least one existing local workspace folder.

## Start Clasp

Point Clasp at one or more existing local workspace folders:

```sh
pocket clasp --workspace ./my-music --port 0
```

You can name multiple workspaces and mark reference libraries read-only (`:ro`):

```sh
pocket clasp \
  --workspace studio=./my-studio \
  --workspace library=./reference-audio:ro \
  --port 0
```

Clasp binds strictly to `127.0.0.1`, prints one JSON startup line containing
its local `url`, `origin`, `port`, workspace aliases and mounted apps, and
serves until `Ctrl-C`.

### Options

| Flag | What it does |
|---|---|
| `--workspace PATH` / `ALIAS=PATH[:ro]` | Authorize a local folder (repeatable; `:ro` prevents write destinations inside that root) |
| `--port N` | Loopback port on `127.0.0.1` (`0` picks an unused port) |
| `--read-only` | Refuse every non-read-only provider with `403` and `pocket.error/v3` |
| `--allow-domain DOMAIN` | Restrict calls to one or more Pocket capability domains (repeatable) |
| `--allow-provider NAME` | Restrict calls to an explicit allowlist of provider names (repeatable) |
| `--app-dir ID=DIR` | Mount a local static micro-app at `/apps/<id>/` (repeatable) |
| `--apps-dir DIR` | Mount every micro-app subfolder containing `index.html` inside `DIR` (repeatable) |
| `--actor-kind-policy` | Enforce `any` (default), `human_only` or `agent_only` attribution across calls |
| `--token-file PATH` | Write the per-process bearer token (`0600`) for non-browser local clients |
| `--agent-token-file PATH` | Write a separate agent-scoped bearer token (`0600`) that refuses `actor_kind: "human"` |
| `--print-token` | Include `bearer_token` and `agent_token` in the startup JSON line |

From Python:

```python
from pocket_music.clasp import ClaspConfig, ClaspWorkspace, make_clasp_server, start_clasp

start_clasp(["studio=./my-studio", "library=./reference-audio:ro"], port=0)
```

## Endpoints (`pocket.clasp/v1`)

Every endpoint runs over loopback HTTP on `127.0.0.1` only. All errors return a
strict `pocket.error/v3` JSON envelope (`schema`, `code`, `error`, `message`,
and optional `hint`).

| Route | Method | Purpose |
|---|---|---|
| `/clasp/v1/info` | `GET` | Gateway version, policy, opaque workspace aliases and mounted apps (never exposes full host paths) |
| `/clasp/v1/capabilities` | `GET` | Delegates to `capabilities_list` (`domain`, `limit`, `cursor`) and annotates each entry with `gateway_allowed` |
| `/clasp/v1/providers` | `GET` | Lists registered public providers (`domain`, `read_only` filters) |
| `/clasp/v1/providers/<name>` | `GET` | Returns a provider's Draft 2020-12 strict input schema (`additionalProperties: false`) and metadata |
| `/clasp/v1/providers/<name>` | `POST` | Validates `arguments` strictly, enforces workspace scope and attribution, calls the exact public Pocket provider and returns `pocket.clasp-result/v1` |
| `/clasp/v1/workspace/files` | `GET` | Depth-bounded, read-only listing of workspace-relative musical files (`.aural`, audio, MIDI, `.als`, scores, JSON) and artifact stores |
| `/clasp/v1/workspace/media/<relpath>` | `GET` | Read-only byte-range audio streaming (`Accept-Ranges: bytes`, `206 Partial Content`) for allowlisted audio formats strictly inside an authorized workspace; no implicit resampling or normalization |
| `/clasp/v1/audit` | `GET` | Bounded in-memory ring buffer of recent gateway calls (provider, status, error code, `actor_kind`, `request_id`, duration) |
| `/clasp/v1/client.mjs` | `GET` | Zero-dependency ES module browser SDK (`ClaspClient`, `ClaspError`) |
| `/apps/<app_id>/...` | `GET` | Serves mounted official and community static micro-apps on the same loopback origin |

### Calling a provider

```json
POST /clasp/v1/providers/identify_audio
Content-Type: application/json
Origin: http://127.0.0.1:<port>
X-Pocket-CSRF: <per-process token>

{
  "workspace": "studio",
  "arguments": {
    "path": "takes/chorus.wav"
  }
}
```

Relative path arguments resolve strictly inside the selected workspace. Any
path that escapes an authorized workspace — via `..`, an absolute path outside
authorized roots, or a symlink pointing outside — is refused with `403` and
`pocket.error/v3`.

Idempotent providers keep their exact `request_id` replay and conflict rules:
repeating an identical call returns the verified receipt (`200`), while changing
inputs under the same `request_id` returns `409` with `code: "idempotency_conflict"`.

## Mounting a community micro-app

A micro-app is a plain folder of static files (`index.html`, JS, CSS) with an
optional `manifest.json`:

```json
{
  "schema": "pocket.clasp-app/v1",
  "title": "My Tuner",
  "description": "Inspect audio identity and pitch hypotheses.",
  "version": "0.1.0",
  "domains": ["audio"]
}
```

Clasp injects `<meta name="pocket-clasp-csrf" content="...">` into HTML files it
serves on its own loopback origin so your app can connect in two lines:

```js
import { ClaspClient } from "/clasp/v1/client.mjs";

const clasp = ClaspClient.fromDocument();
const info = await clasp.info();
const audio = await clasp.call("identify_audio", { path: "takes/chorus.wav" });
```

Mount a single app folder with `pocket clasp --workspace ./my-music --app-dir my-tuner=./my-tuner`, or mount an entire directory of micro-apps (such as a separate `pocket-apps` checkout) with `pocket clasp --workspace ./my-music --apps-dir ../pocket-apps/apps`.

## Security boundary and limits

- **Loopback only:** Clasp refuses any host other than `127.0.0.1`.
- **Browser boundary protection:** Exact `Host` matching, cross-origin and
  `Sec-Fetch-Site: cross-site` refusal, restrictive `Content-Security-Policy`
  (`default-src 'self'`), `Cache-Control: no-store`, bounded request sizes
  (2 MiB default) and constant-time CSRF / bearer token verification.
- **Human vs. agent attribution:** Requests authenticated with the agent-scoped
  bearer token (`--agent-token-file`) are refused (`403`) if they attempt to
  submit `actor_kind: "human"`.
- **Not a host sandbox:** Like [practice review](practice-review.md) and the
  [local workspace](workspace.md), Clasp protects the browser and app boundary;
  it is not an OS sandbox against another local process running as your user.

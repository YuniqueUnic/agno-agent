# Agno Agent

A personal AI assistant you can message over **iMessage, WhatsApp, Telegram, SMS, and email**, built on [Agno AgentOS](https://docs.agno.com/) and [Photon](https://photon.codes).

Because it connects outbound to Photon's Socket.IO event stream, it needs **no public webhook URL or tunnel**, persists conversation history and user memories on disk, and only requires **one API key** (`OPENROUTER_API_KEY`) to get started.

## What it does

- **One-key model setup:** Uses [OpenRouter](https://openrouter.ai) with `openai/gpt-5-mini` by default, or any tool-calling model you set in `AGNO_MODEL` (set `AGNO_MODEL=openrouter/free` to try it on a free OpenRouter account with no credits).
- **Persistent history and cross-session memory:** Stores conversation runs and learned user memories in SQLite (`/data/agno.db`).
- **Restart-safe event delivery:** Persists the Photon event-stream cursor atomically (`/data/photon-cursor.json`) so deploys or restarts resume without missing messages.
- **Multimodal replies:** Understands images (including HEIC attachments) sent over messaging apps, marks your messages read, and shows typing indicators while composing replies.
- **Zero-key built-in tools:**
  - `get_current_time` — looks up the current date and time in UTC or any IANA time zone.
  - `fetch_webpage` — reads public HTTP/HTTPS links you text it so it can summarize or answer questions (blocks private/local network addresses and caps response size).
  - Conversation-scoped `PhotonTools` (`list_messages`, `send_message`) — confined to the active conversation.
- **Sender allowlist:** When `PHOTON_ALLOWED_USERS` is set, only listed phone numbers or handles receive replies; unknown senders are silently skipped.
- **No third-party telemetry:** Agno telemetry is disabled by default.

## Deploy on Railway with Photon

1. Open the [Photon Beta dashboard](https://app.beta.photon.codes/project/new?template=agno-agent) and choose **Agno Agent** (starts with a shared iMessage line by default, or pick any supported channel).
2. Paste your **OpenRouter API key** (`OPENROUTER_API_KEY`, from [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys)). Photon automatically injects `PHOTON_PROJECT_ID`, `PHOTON_API_KEY`, `PHOTON_API_URL`, and `PHOTON_ALLOWED_USERS`.
3. Click deploy. Railway builds the pinned Dockerfile and runs one replica with a volume mounted at `/data`. The volume uses your plan's default size.

Once live, text your Photon line:

- *"Remember that my project is Cedar, and what time is it in Tokyo?"*
- *"What did I say my project is called?"*
- *"Summarize https://photon.codes"*

## Run it yourself

Because the agent uses Photon's outbound event stream, you can run it locally on a laptop or server with no public URL or tunnel.

### Option 1: Run locally with `uv`

1. Install [uv](https://docs.astral.sh/uv/) (Python 3.12+).
2. Create your `.env` file from the example:

   ```sh
   cp .env.example .env
   ```

   Fill in `PHOTON_PROJECT_ID`, `PHOTON_API_KEY`, and `OPENROUTER_API_KEY` (optionally set `PHOTON_ALLOWED_USERS` to your E.164 phone number or email). To call the AgentOS API yourself, also set `OS_SECURITY_KEY`:

   ```sh
   openssl rand -hex 32
   ```

3. Install locked dependencies and start the agent:

   ```sh
   uv sync --frozen --no-dev
   uv run python -m agno_agent
   ```

The server listens on `http://127.0.0.1:8000` (health check at `GET /health`), connects to Photon's event stream, and writes SQLite and cursor files under `./data/`. Every AgentOS route except `/`, `/health` and `/info` requires `Authorization: Bearer <OS_SECURITY_KEY>`; the docs pages are off. Without a key, the agent generates a random one at each start, so the API stays locked.

### Option 2: Run locally with Docker

1. Create and fill in `.env` as above (`cp .env.example .env`).
2. Build and start the container:

   ```sh
   docker compose up --build
   ```

State is stored in the `agno-agent-data` Docker volume mounted at `/data`. The port is published on `127.0.0.1` only.

## Environment variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `PHOTON_PROJECT_ID` | Yes | — | Photon project ID (`pho_prj_...`). |
| `PHOTON_API_KEY` | Yes | — | Photon project API key (`pho_sk_...`). |
| `OPENROUTER_API_KEY` | Yes | — | OpenRouter API key (`sk-or-...`). |
| `AGNO_MODEL` | No | `openai/gpt-5-mini` | Any OpenRouter model ID that supports tool calling (use `openrouter/free` on a free account with no credits). |
| `PHOTON_API_URL` | No | `https://api.photon.codes` | Photon API origin. |
| `PHOTON_API_VERSION` | No | `2026-07-01` | Photon API date the agent's code is written against. Change it only together with the code. |
| `PHOTON_ALLOWED_USERS` | No | *(empty)* | Comma-separated E.164 phone numbers or handles allowed to talk to the agent. Empty allows everyone. |
| `DATA_DIR` | No | `./data` (`/data` in Docker) | Directory for `agno.db` and `photon-cursor.json`. |
| `OS_SECURITY_KEY` | No | *(random per start)* | Bearer token for the AgentOS API; every route except `/`, `/health` and `/info` requires it. Generated automatically on Railway. |
| `HOST` | No | `127.0.0.1` (`0.0.0.0` in Docker) | HTTP bind host. |
| `PORT` | No | `8000` | HTTP bind port (injected automatically on Railway). |
| `AGNO_HISTORY_RUNS` | No | `8` | Number of recent runs included in conversation context. |

## Development

```sh
uv sync --frozen
uv run ruff check src tests
uv run mypy
uv run pytest
npx --yes @photon-ai/template@latest check photon.jsonc
```

## License

Apache-2.0 — see [LICENSE](./LICENSE).

# mcp-dbclient

[![PyPI](https://img.shields.io/pypi/v/mcp-dbclient?cacheSeconds=3600)](https://pypi.org/project/mcp-dbclient/)
[![Downloads](https://pepy.tech/badge/mcp-dbclient)](https://pepy.tech/projects/mcp-dbclient)
[![Glama](https://glama.ai/mcp/servers/xsismadn3ss/mcp-dbclient/badges/score.svg)](https://glama.ai/mcp/servers/xsismadn3ss/mcp-dbclient)

[![M8ven Score](https://m8ven.ai/badge/mcp/xsismadn3ss/mcp-dbclient)](https://m8ven.ai/mcp/xsismadn3ss/mcp-dbclient?s=readme)


[![Dbclient MCP server](https://mcprush.com/badge/dbclient-mcp/card.svg)](https://mcprush.com/to/dbclient-mcp?ref=badge)

<!-- mcp-name: io.github.xsismadn3ss/mcp-dbclient -->

Published on **PyPI**: https://pypi.org/project/mcp-dbclient/
Source code: https://github.com/xsismadn3ss/mcp-dbclient

A **local MCP server** + interactive CLI that lets an agent (OpenCode and other harnesses) query
databases you have configured **without ever knowing your username or password**.

You configure credentials once in your terminal (`dbclient add`). The agent only ever sees an
**alias + engine type** (`"test db"`, `postgres`, …) and runs queries through the MCP tools.
Credentials live encrypted on your machine, in SQLite.

Supports **PostgreSQL, MySQL, SQL Server, MongoDB and Redis**, on **Windows and Linux**.

## Installation

**Requirement:** have [uv](https://docs.astral.sh/uv/getting-started/installation/) installed
(a single executable; it also installs and manages Python ≥ 3.11 for you). There are two ways
to use `mcp-dbclient`:

### A) Nothing to install: on-demand `uvx` (recommended for MCP)

`uvx` downloads the package into an ephemeral environment and runs it without any global
install — ideal so OpenCode launches it only when your session needs it (see
[Configuring the MCP in OpenCode](#configuring-the-mcp-in-opencode)). The first run downloads
from PyPI; afterwards it reuses uv's cache. The data directory (connections and audit log) is
the same as always, so your configurations persist across sessions.

Try it in a terminal:

```bash
uvx mcp-dbclient --help
```

### B) Installed as a global tool

```bash
uv tool install mcp-dbclient   # puts `dbclient` and `mcp-dbclient` on your PATH (or use pipx)
```

Development mode, from a clone of the repo:

```bash
uv sync
uv run dbclient --help
```

### Extra requirement, SQL Server only

SQL Server uses Microsoft's ODBC driver (the program detects it for you; you never pick a driver):

- **Windows**: install the *Microsoft ODBC Driver 18 for SQL Server* if you don't have it.
- **Linux**: install `unixodbc` and Microsoft's `msodbcsql18` package
  (you may need to add Microsoft's repo to `apt`). Verify with `odbcinst -q -d`.

## Quick usage

```bash
dbclient add     # wizard: database type, alias and credentials (with connection test and retries)
dbclient list    # saved connections (alias, type, status) — never credentials
dbclient list --test   # same, but live-pings every server
dbclient remove  # remove a connection (asks for confirmation)

dbclient mcp                          # MCP server over stdio (for OpenCode and other local harnesses)
dbclient mcp --transport http --port 8000   # MCP server over HTTP (streamable-http, local only)
```

In `add`, for relational engines you only enter **host, port, username, password, database**
(the program builds the URL internally and encodes special characters). For MongoDB and Redis
you paste their native connection string (`mongodb://…`, `redis://…`).

## Configuring the MCP in OpenCode

The recommended form is **`uvx`**: nothing is installed globally; OpenCode starts the server
only while your session needs it, in an ephemeral environment created by `uv` (the first run
downloads the package from PyPI and then reuses the cache; the process also ends when the
session closes). You only need [uv](https://docs.astral.sh/uv/getting-started/installation/)
installed — follow the instructions on that page for your operating system.

In your `opencode.json`:

```json
{
  "mcp": {
    "dbclient": {
      "type": "local",
      "command": ["uvx", "mcp-dbclient", "mcp"],
      "enabled": true
    }
  }
}
```

### Alternative: with the tool installed

If you used option B (`uv tool install mcp-dbclient`), point straight at the binary:

```json
{
  "mcp": {
    "dbclient": {
      "type": "local",
      "command": ["dbclient", "mcp"],
      "enabled": true
    }
  }
}
```

Over HTTP (start the server separately with `dbclient mcp --transport http`):

```json
{
  "mcp": {
    "dbclient": {
      "type": "remote",
      "url": "http://127.0.0.1:8000/mcp",
      "enabled": true
    }
  }
}
```

## Tools the agent sees

| Tool | Parameters | What it does |
|------|-----------|----------|
| `list` | `check?: bool` | Lists alias, type and status. With `check=true` it live-pings each connection. |
| `query_options` | — | Accepted query formats per engine, with examples. |
| `query` | `alias`, `text_query`, `max_rows?` | Runs **one** query (read or write) and returns the result. |
| `test_conn` | `alias` | Validates the connection and returns its status. |

Query formats:

- **Postgres / MySQL / SQL Server**: plain-text SQL, one statement per call.
- **Redis**: one command per call, e.g. `GET user:1`.
- **MongoDB**: JSON as text, e.g.
  `{"collection":"users","operation":"find","filter":{"active":true},"limit":50}`
  (`insertOne`, `updateOne`, `deleteMany`, `aggregate`, etc. are also supported).

## Security — what it guarantees and what it doesn't

**Guarantees**

- The agent **never** receives username, password, host or connection string: only alias and type.
- Credentials are stored **encrypted (Fernet)** in SQLite; the master key lives in the
  **operating system keyring** (Credential Manager on Windows, Secret Service on Linux),
  never next to the database. With no keyring available you can use the
  `DBCLIENT_MASTER_KEY` environment variable; if that is also unset, the program explicitly
  warns that it will store credentials in plaintext (degraded mode) instead of doing so silently.
- Errors returned to the agent pass through a redactor that strips passwords/DSNs.
- Every operation lands in a local audit log (`audit.jsonl`): alias, type, operation and rows
  affected — no results or secrets.

**Does not guarantee**

- **The agent can write**: by MVP design, write queries are allowed. Use a **least-privilege
  database user dedicated** to this tool; with an admin user, a mistaken agent query can delete
  data. The audit log helps reconstruct what happened, not prevent it.
- HTTP mode has no authentication and binds `127.0.0.1` by default: do not expose it to the network.
- If you lose the master key (keyring wiped / another machine), encrypted connections cannot be
  recovered: re-create them with `dbclient add`.

## Data and configuration

| System | Data directory |
|--------|----------------|
| Windows | `%LOCALAPPDATA%\mcp-dbclient\mcp-dbclient\` |
| Linux | `~/.local/share/mcp-dbclient/` |

It contains `connections.db` (SQLite) and `audit.jsonl`. You can override it with the
`DBCLIENT_HOME` environment variable (useful in tests and controlled environments).

## Development

```bash
uv sync --all-groups
uv run pytest -q            # unit + CLI + MCP tests (no real databases needed)
docker compose up -d        # local test databases for manual integration (see docker-compose.yml)
uv run dbclient mcp         # server over stdio
```

Docker test credentials (`docker-compose.yml`): `testuser/testpass`, databases `testdb`;
SQL Server `sa/Testpass1!`. Local ports `15432/13306/11433/17017/16379` to avoid clashing with
local installations.

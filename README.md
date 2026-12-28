<img src="errorengine/pages/static/img/logo.svg" align="right" width="60">

# ErrorEngine

[![Python 3.11–3.15](https://img.shields.io/badge/python-3.11%E2%80%933.15-blue?style=for-the-badge)](https://www.python.org/downloads/)
[![Flask](https://img.shields.io/badge/flask-3.x-lightgrey?style=for-the-badge)](https://flask.palletsprojects.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](https://opensource.org/licenses/MIT)

A lightweight, self-hosted error monitor for databases and APIs.  
You write a query that returns the problems: ErrorEngine runs it on a schedule and tells the right people when new rows appear. No agents to install.

![ErrorEngine dashboard](docs/screenshot-dashboard.png)

---

## Features

- **Databases and APIs** — Oracle, PostgreSQL, MySQL/MariaDB, SQL Server, SQLite, IBM i (AS/400), HTTP/JSON sources
- **Notifications** — Email (any SMTP server or Microsoft 365), webhook, Telegram, Microsoft Teams, Slack; reminders while an error stays open; a pause for planned work
- **Triage** — Assign an error to who is on it, or ignore it
- **Conditional routing** — Different recipients and channels depending on the content of each error
- **Scheduling** — Intervals, time windows, days of the week
- **Reliable delivery** — Failed notifications are retried; an alert when a query cannot read its source; health check for external monitors
- **Self-hosted** — Single-user login, works without Internet access, your data stays on your server

---

## How it works

1. **Source**: a database connection, or an HTTP address that answers with JSON.
2. **Query**: what to read from the source, and how often. It returns rows only when something is wrong, one row for each problem.
3. **Errors**: each row is an error. The key fields you choose, as the number of an order, say which one: a row with the same values at the next check is the same error.
4. **Notifications**: a new error is sent once, by email and to the channels of the query. Routing rules can choose who gets it from what it contains. What is not delivered is tried again.
5. **Reminders**: if you turn them on, an error that stays open is sent again at intervals. Who takes care of it assigns it, and they stop.
6. **Resolved**: when its row no longer comes back, the error closes by itself.

It runs as a single process, `serve.py`, and keeps everything in its folder. Its parts:

- the web server, with the pages and the API
- the scheduler, which every minute runs the queries that are due
- `instance/`: the database, SQLite, with the configuration, the errors and the logs of the checks; the passwords and tokens in it are encrypted
- `.env`: the settings, with the key that encrypts them
- `logs/`: the log of the server

---

## Quick start

**Windows**: install [Python](https://www.python.org/downloads/), download ErrorEngine (on this page, *Code* → *Download ZIP*), unpack it and double-click `start.bat`.

**Linux and macOS**, with Python 3.11 to 3.15:

```bash
git clone https://github.com/mpescimoro/ErrorEngine.git
bash ErrorEngine/start.sh
```

**Docker**:

```bash
git clone https://github.com/mpescimoro/ErrorEngine.git
cd ErrorEngine
docker compose run --rm errorengine --set-password
docker compose up -d
```

The first time it installs what ErrorEngine needs, which takes a few minutes, and asks you to choose the password of the user `admin`. Then open **http://127.0.0.1:5000** and make [your first monitor](docs/getting-started.md).

From there, [Installation](docs/installation.md) says how to start it with the computer, open it from the others, update it and back it up. Two things to do soon:

- Save a copy of `ERRORENGINE_ENCRYPTION_KEY`, in `.env`, apart: without it the saved passwords cannot be read (see [Saved passwords and tokens](docs/configuration.md#saved-passwords-and-tokens)).
- To notify by email, put an SMTP server or Microsoft 365 in `.env` (see [Email](docs/configuration.md#email)); the channels need nothing there.

To read IBM i, ErrorEngine needs Java too: [two steps](docs/ibmi-driver.md).

---

## Screenshots

| Dashboard | Statistics | Query detail |
|-----------|------------|--------------|
| ![Dashboard](docs/screenshot-dashboard.png) | ![Statistics](docs/screenshot-stats.png) | ![Query detail](docs/screenshot-query.png) |

---

## Documentation

|   |   |
|---|---|
| [Getting started](docs/getting-started.md) | Your first monitor, step by step |
| [Installation](docs/installation.md) | Windows, Linux and Docker: start with the computer, HTTPS, updates, backup |
| [Configuration](docs/configuration.md) | Settings, sign-in, email, database drivers, channels, security |
| [Routing rules](docs/routing-rules.md) | Different recipients and channels depending on the error, 15 operators |
| [API](docs/api-reference.md) | REST endpoints for scripts and external monitors |
| [Email templates](docs/templates.md) | Custom notification emails |
| [IBM i](docs/ibmi-driver.md) | AS/400 through JT400: Java, the driver, the connection |
| [FAQ](docs/faq.md) | Common questions and troubleshooting |

---

## Changelog & Roadmap

See [CHANGELOG.md](CHANGELOG.md) for version history and [ROADMAP.md](docs/ROADMAP.md) for planned work.

---

MIT License — [mpescimoro](https://github.com/mpescimoro) — `<°))><`

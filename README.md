<img src="errorengine/pages/static/img/logo.svg" align="right" width="60">

# ErrorEngine

[![Tests](https://img.shields.io/github/actions/workflow/status/mpescimoro/ErrorEngine/ci.yml?branch=main&style=for-the-badge&label=tests)](https://github.com/mpescimoro/ErrorEngine/actions/workflows/ci.yml)
[![Python 3.11–3.15](https://img.shields.io/badge/python-3.11%E2%80%933.15-blue?style=for-the-badge)](https://www.python.org/downloads/)
[![Flask](https://img.shields.io/badge/flask-3.x-lightgrey?style=for-the-badge)](https://flask.palletsprojects.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](https://opensource.org/licenses/MIT)

A lightweight, self-hosted error monitor for databases and APIs.  
You write a query that returns the problems. ErrorEngine runs it on a schedule and tells the right people when a new one appears. There are no agents to install.

![ErrorEngine dashboard](docs/screenshot-dashboard.png)

---

## Features

- **Databases and APIs** — Oracle, PostgreSQL, MySQL/MariaDB, SQL Server, SQLite, IBM i (AS/400), and HTTP addresses that answer with JSON
- **Notifications** — Email through any SMTP server or Microsoft 365, Microsoft Teams, Slack, Telegram and webhooks, with reminders while an error stays open
- **Conditional routing** — Different recipients and channels depending on the content of each error
- **Triage** — Assign an error to whoever is working on it, or ignore it
- **Scheduling** — Intervals, time windows and days of the week, with a pause for planned work
- **Reliable delivery** — Failed notifications are tried again, and an alert tells you when a source cannot be read or an address does not work
- **Self-hosted** — One process, no Internet access needed, and your data stays on your server

---

## Who it is for

ErrorEngine fits when your problems are already rows in a database or in an API, such as blocked orders, failed jobs or messages that nobody processed. Someone has to write the `SELECT` that finds them. In return, every row becomes a problem with a story of its own: notified once, assigned, and closed when it goes away.

---

## How it works

1. A **source** is a database connection, or an HTTP address that answers with JSON.
2. A **query** says what to read from the source, and how often. It returns rows only when something is wrong, one row for each problem.
3. Each row is an **error**. You choose the key fields, such as the order number, and ErrorEngine uses them to recognize the same error at the next check.
4. A new error is **notified** once, by email and to the channels of the query. If you turn on the reminders, it is sent again until somebody takes care of it.
5. When its row no longer comes back, the error is **resolved** by itself.

ErrorEngine is a single process and keeps everything in its folder:

- `instance/` has the database, a SQLite file with the configuration, the errors and the run logs;
- `.env` has the settings, and the key that encrypts the passwords saved in the database;
- `logs/` has the log of the server.

---

## Quick start

**Windows**: install [Python](https://www.python.org/downloads/), download [ErrorEngine](https://github.com/mpescimoro/ErrorEngine/archive/refs/heads/stable.zip), unpack it and double-click `start.bat`.

**Linux and macOS**, with Python 3.11 to 3.15:

```bash
git clone --branch stable https://github.com/mpescimoro/ErrorEngine.git
bash ErrorEngine/start.sh
```

**Docker**:

```bash
git clone --branch stable https://github.com/mpescimoro/ErrorEngine.git
cd ErrorEngine
docker compose run --rm errorengine --set-password
docker compose up -d
```

The first time, ErrorEngine installs what it needs, which takes a few minutes, and asks you to choose the password of the user `admin`. Then open **http://127.0.0.1:5000** and create [your first monitor](docs/getting-started.md).

Recommended next steps:

- Save a copy of `ERRORENGINE_ENCRYPTION_KEY`, which is in `.env`, in a password manager. Without it, nobody can read [the saved passwords](docs/configuration.md#saved-passwords-and-tokens) any more.
- To notify by email, write your [SMTP server or Microsoft 365](docs/notifications.md#email) in `.env`. Teams, Slack, Telegram and webhooks are set up in the pages.
- With Docker, set [your time zone](docs/installation.md#docker). Until then, dates and schedules are in UTC.

[Installation](docs/installation.md) explains how to start ErrorEngine with the computer, open it from other computers, update it and back it up. To read IBM i you also need [Java and a driver](docs/ibmi-driver.md).

---

## Screenshots

| Dashboard | Statistics | Query detail |
|-----------|------------|--------------|
| ![Dashboard](docs/screenshot-dashboard.png) | ![Statistics](docs/screenshot-stats.png) | ![Query detail](docs/screenshot-query.png) |

---

## Documentation

|   |   |
|---|---|
| [Your first monitor](docs/getting-started.md) | From a new installation to the first error, step by step |
| [Installation](docs/installation.md) | Windows, Linux and Docker, HTTPS, updates and backup |
| [Queries](docs/queries.md) | Databases and HTTP addresses, key fields, schedules, reminders |
| [Notifications](docs/notifications.md) | Email, Teams, Slack, Telegram and webhooks |
| [Routing rules](docs/routing-rules.md) | Different recipients and channels for each error, with 15 operators |
| [Email templates](docs/templates.md) | How to write your own emails |
| [Configuration](docs/configuration.md) | All the settings, sign-in, database drivers, security |
| [IBM i](docs/ibmi-driver.md) | How to read IBM i (AS/400) |
| [API](docs/api-reference.md) | How scripts can use ErrorEngine |
| [FAQ](docs/faq.md) | Common questions and troubleshooting |

---

## What's next

The plan for the next versions is in [What's next](docs/whats-next.md), and what changed in each version is in [CHANGELOG.md](CHANGELOG.md).

If something does not work or is missing, [open an issue](https://github.com/mpescimoro/ErrorEngine/issues). For a vulnerability, follow [SECURITY.md](.github/SECURITY.md) instead. To work on the code, see [CONTRIBUTING.md](.github/CONTRIBUTING.md).

---

MIT License — [mpescimoro](https://github.com/mpescimoro) — `<°))><`

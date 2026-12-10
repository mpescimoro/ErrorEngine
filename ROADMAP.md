# Roadmap

Planned work, in order. Released versions are in [CHANGELOG.md](CHANGELOG.md).

## Next

The work before the public launch, below.

## Before public launch

A patch of 2.6 for each step, up to 3.0.0, the public launch.

- [ ] **2.6.3 Pillars.** Fixtures at the edges of the tests. A contract for each database driver: how its database reads the text of a query, its read-only mode, the fields of its form; with it the check of statements that change data reads MySQL as MySQL does (`\'`, `--` only before a space, `"..."` as text, `#`), `q'[...]'` of Oracle, and PostgreSQL where `standard_conforming_strings` is off. PostgreSQL through psycopg 3, one statement per execution; read-only enforced on MariaDB too. One file for each type of channel; SMTP as a class; the sources with a minimal registry
- [ ] **2.6.4 Pages.** The JavaScript and the styles out of the templates, then a Content-Security-Policy with no exceptions
- [ ] **2.6.5 Layout** for who contributes: the code in a folder of its own, grouped by role (sources, notifications, pages), and in the root only what starts ErrorEngine; ROADMAP in `docs/`, SECURITY and CONTRIBUTING in `.github/`, and in CONTRIBUTING a line for each folder and module
- [ ] **2.6.6 First start.** Setup in one step: at the first start ErrorEngine creates `.env`, generates the encryption key and asks for the password, without commands to copy; **Your first monitor** in Getting started to match. Listening on this computer only unless set otherwise (`ERRORENGINE_HOST`), said at startup, Docker apart. A README that says how ErrorEngine works in a few steps (source, query, rows that become errors, their identity from the key fields, notifications, reminders, resolution) and its parts, a line each; no diagrams
- [ ] **2.6.7 Distribution.** Every database driver installed by default, and `requirements-override.txt` for who chooses their own. Every dependency pinned to a version, the indirect ones too, so that two installations are the same. Docker image. A backup of ErrorEngine's database while it runs, and the way back tried

3.0.0 does not come out while one of these is true:

1. a known way past the check of statements that change data, with no test and no documentation
2. a saved password that can go to a host other than the saved one
3. a failing test on a declared Python version
4. a page that breaks the Content-Security-Policy
5. a clean installation, or Docker, that does not get to the first monitor
6. backup and restore not tried
7. a known vulnerability in the dependencies, not mitigated
8. the upgrade from 2.6.1 not tried

## After public launch

- Daily summary of the open errors
- Settings editable in **Settings** instead of `.env`
- Error history with search and export
- Several users with the same rights, and a log of who did what
- API: every read documented, dates in one format, a read-only token
- Notifications sent from a queue of their own: attempts counted for each recipient and channel, not for the error, and a check that no longer waits for its deliveries; an alert to `ERRORENGINE_ADMIN_EMAILS` when a notification ends as **Not delivered**
- A database that does not answer holds back no other: a limit on the checks running at once on each connection, and a connection that fails for all its queries waits as one, instead of query by query
- A limit in bytes on the answer of an HTTP source and on a value in an email, as `MAX_ROWS` limits the rows
- `MAX_ROWS` limits the memory too: rows read from PostgreSQL and MySQL a few at a time (server-side cursors), as their drivers load the whole result before ErrorEngine counts it
- Read-only enforced by Oracle (`SET TRANSACTION READ ONLY`), tried on a real server
- HTTP sources, webhooks, Teams and Slack check the address they connect to, not only the one the name had a moment before (DNS rebinding)
- A link to the error in each notification, once ErrorEngine knows the address it is opened at
- A warning when a query that returns rows at every check returns none for longer than usual
- Saved passwords and tokens bound to their record, so that one moved to another row of the database cannot be decrypted there

### If asked

- Google Chat, ntfy, signed webhooks
- A notice when an error is resolved
- Reminders that go to another recipient after some hours
- Basic auth and a request body in the form of HTTP sources (the source reads them already)
- **Statistics** in a few milliseconds with months of errors too, with indexes that hold the columns it reads

## Development

- Tests of the pages in a real browser; the drivers tested against real databases in CI (PostgreSQL, MySQL and MariaDB from 2.6.3, then SQL Server), starting from what only a server shows, as the read-only transaction
- A clock the tests can move, and tests of a failure at each step of a check (read, compare, save, notify)
- The foreign keys of SQLite enforced (`PRAGMA foreign_keys`), once every delete in the code is checked against them
- Project guidelines and policies: security reporting (SECURITY.md), contributing (CONTRIBUTING.md) and feature requests (REQUESTS.md).
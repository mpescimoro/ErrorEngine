# Roadmap

Planned work, in order. Released versions are in [CHANGELOG.md](CHANGELOG.md).

## Next

- [ ] Routing rules for channels too; the rule tester in the query form (the API has it already)
- [ ] Slack integration
- [ ] Run now and Test do not hold a server thread

## Before public launch

- [ ] Setup in one step: at the first start the start script creates `.env`, generates the encryption key and asks for the password, without commands to copy; **Your first monitor** in Getting started to match
- [ ] A README that says how ErrorEngine works in a few steps (source, query, rows that become errors, their identity from the key fields, notifications, reminders, resolution) and its parts, a line each; no diagrams
- [ ] Cleanup: dead code, comments longer than they need to be, redundant or abandoned tests, and the longest functions made shorter (`check_query` and `_notify_pending` are about 200 lines each)
- [ ] Layout for who contributes: the code in a folder of its own, grouped by role (sources, notifications, pages), and in the root only what starts ErrorEngine; ROADMAP in `docs/`, SECURITY and CONTRIBUTING in `.github/`, and in CONTRIBUTING a line for each folder and module
- [ ] Database drivers installed when a connection needs them, without a restart (SQLite stays built in); IBM i also needs Java on the machine
- [ ] Docker image
- [ ] Every dependency pinned to a version, the indirect ones too, so that two installations are the same

## After public launch

- Daily summary of the open errors
- Settings editable in **Settings** instead of `.env`
- Error history with search and export
- Several users with the same rights, and a log of who did what
- API: every read documented, dates in one format, a read-only token
- A Content-Security-Policy header, once the pages no longer have inline scripts

### If asked

- Google Chat, ntfy, signed webhooks
- A notice when an error is resolved
- Reminders that go to another recipient after some hours
- Basic auth and a request body in the form of HTTP sources (the source reads them already)

## Development

- Tests of the pages in a real browser; the drivers tested against real databases (PostgreSQL, MySQL, SQL Server) in CI
- Project guidelines and policies: security reporting (SECURITY.md), contributing (CONTRIBUTING.md) and feature requests (REQUESTS.md).
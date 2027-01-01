# What's next

This is the plan for the next versions, without dates. Each list starts with what comes first, and the order can change with what people ask for.

If you need something that is here, or something that is missing, [open an issue](https://github.com/mpescimoro/ErrorEngine/issues) and say what you would use it for. The [CHANGELOG](../CHANGELOG.md) has what is already done.

## New features

- A daily summary of the open errors
- One alert for a connection that fails, instead of one for each of its queries
- Actions on many errors at once
- Settings that can be edited in **Settings** instead of `.env`
- An error history with search and export
- Several users with the same rights, and a log of who did what
- API: every answer documented, and a token that can only read
- A warning when a query that always returns rows has returned none for longer than usual

## Under the hood

- Notifications sent from a queue of their own, with the attempts counted for each recipient, so that a check no longer waits for its deliveries
- A limit on the checks that run at once on the same connection, so that a slow database does not hold back the others
- Less memory for large results: the rows of PostgreSQL and MySQL read a few at a time
- HTTP sources, webhooks, Teams and Slack that check the address they connect to, and not only the one the name had a moment before (DNS rebinding)
- Saved passwords and tokens bound to their record, so that a copy of one in another row of the database cannot be decrypted

## Databases

- Read-only transactions on Oracle, tried on a real server
- Version 21 of the IBM i driver (JT400), tried on a real IBM i
- IBM i without Java, through Mapepire, which needs a server on the IBM i

## If somebody asks

- Google Chat, ntfy, signed webhooks
- A notice when an error is resolved
- Reminders that go to somebody else after some hours
- A request body for the HTTP sources
- **Statistics** in a few milliseconds even with months of errors

## Development

- The tests and `start.bat` on Windows too, in CI
- SQL Server tested on a real server in CI, like PostgreSQL, MySQL and MariaDB
- The foreign keys of SQLite enforced, once every delete in the code is checked against them
- A guide to requesting features (REQUESTS.md)

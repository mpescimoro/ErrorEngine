# Roadmap

This is the planned work, in order. The [CHANGELOG](../CHANGELOG.md) has the versions already released.

## Next: 3.0.0, the public launch

The work before the launch is done. 3.0.0 does not come out while one of these is true:

1. there is a known way past the check of the statements that change data, with no test and no documentation
2. a saved password can go to a host other than the saved one
3. a test fails on a supported version of Python
4. a page breaks the Content-Security-Policy
5. a clean installation, or Docker, does not get to the first monitor
6. backup and restore have not been tried
7. a dependency has a known vulnerability that is not mitigated
8. the upgrade from 2.6.1 has not been tried

## After the launch

- A daily summary of the open errors
- One alert for a connection that fails, instead of one for each of its queries
- Actions on many errors at once
- Settings that can be edited in **Settings** instead of `.env`
- An error history with search and export
- Several users with the same rights, and a log of who did what
- API: every answer documented, and a token that can only read
- Notifications sent from a queue of their own, with the attempts counted for each recipient, so that a check no longer waits for its deliveries
- A limit on the checks that run at once on the same connection, so that a slow database does not hold back the others
- Less memory for large results: the rows of PostgreSQL and MySQL read a few at a time
- Read-only transactions on Oracle, tried on a real server
- IBM i without Java, through Mapepire, which needs a server on the IBM i
- HTTP sources, webhooks, Teams and Slack that check the address they connect to, and not only the one the name had a moment before (DNS rebinding)
- A warning when a query that always returns rows has returned none for longer than usual
- Saved passwords and tokens bound to their record, so that a copy of one in another row of the database cannot be decrypted

### If somebody asks

- Google Chat, ntfy, signed webhooks
- A notice when an error is resolved
- Reminders that go to somebody else after some hours
- A request body for the HTTP sources
- **Statistics** in a few milliseconds also with months of errors

## Development

- The tests and `start.bat` on Windows too, in CI
- SQL Server tested on a real server in CI, like PostgreSQL, MySQL and MariaDB
- The foreign keys of SQLite enforced, once every delete in the code is checked against them
- A guide to requesting features (REQUESTS.md)

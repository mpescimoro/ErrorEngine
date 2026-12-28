# FAQ

## How it works

### Is it real-time?

No. Each query runs on a schedule, from once a minute to once a day. A problem that comes and goes between two checks is not seen. See [Schedule](queries.md#schedule).

### How does it know that an error is new?

You choose the key fields of each query, such as the order number. A row with values that are not among the open errors is a new error, and it is notified. A row with the same values is the same error, and it is not. See [Key fields](queries.md#key-fields).

### What about rows that come and go?

Set **Resolved after** in the query, so that an error stays open until its row has been missing for some checks. See [When an error is resolved](queries.md#when-an-error-is-resolved).

### Can I monitor several databases?

Yes. Create one connection for each database, and choose it in the query.

### Do I need an email server?

No. You can use only the [channels](notifications.md#channels), such as Teams, Slack or Telegram, or only the pages of ErrorEngine.

### What if a notification cannot be delivered?

ErrorEngine tries again, and the error says to whom it did not arrive and why. See [When a notification cannot be delivered](notifications.md#when-a-notification-cannot-be-delivered).

### What happens if a query cannot read its data?

The query shows **Failing**, and its open errors stay as they are. After 3 failed checks in a row you get an alert. See [When a source cannot be read](queries.md#when-a-source-cannot-be-read).

### What do Resolve, Assign and Ignore do?

**Resolve** closes an error, **Assign** records who is working on it, and **Ignore** takes it out of the list. See [When an error is resolved](queries.md#when-an-error-is-resolved).

### How do I stop the notifications during planned work?

Use **Pause notifications** on the Dashboard. See [Planned work](notifications.md#planned-work).

## Troubleshooting

### ErrorEngine does not start

The console, or `logs/errorengine.log`, says why.

- "The dependencies are not all installed": the lines above it say which one, and why. You can leave out a database driver that your system does not support, see [Choosing the drivers](configuration.md#choosing-the-drivers).
- "ERRORENGINE_ENCRYPTION_KEY is missing": the key is no longer in `.env`. Put it back from your copy, see [If the key is lost](configuration.md#if-the-key-is-lost).
- "Cannot listen": another program uses the port. Often it is ErrorEngine itself, already running as a service or a scheduled task. If it is not, choose another port with `ERRORENGINE_PORT`.
- "The database is of an older version": see [From a version before 2.6.1](installation.md#from-a-version-before-261).

### Other computers cannot open it

By default only the computer that runs ErrorEngine can open it. See [From other computers](installation.md#from-other-computers).

### Nobody can sign in

The sign-in page says what is wrong.

- If there is no password, or nobody remembers it, [choose a new one](configuration.md#sign-in).
- After 5 wrong passwords in a row, the address they came from waits a minute. If everybody has to wait, ErrorEngine is behind a reverse proxy and needs `ERRORENGINE_TRUSTED_PROXY`, see [With HTTPS](installation.md#with-https).
- With `ERRORENGINE_HTTPS=true`, open ErrorEngine with `https://`.

### A database does not connect

**Settings** shows, under **Database connections**, whether its driver is ready and what it still needs. For IBM i see [its own page](ibmi-driver.md).

- If ErrorEngine is in Docker and the database is on the same computer, see [A database on the same computer](installation.md#a-database-on-the-same-computer).
- "attempt to write a readonly database" is about a SQLite file in WAL mode. ErrorEngine can read it while its own program has it open. At other times, the user of ErrorEngine must be able to write both the file and its folder.

### Emails do not arrive

1. Click **Send test email** in **Settings**: it shows the error.
2. If the test arrives and the notifications do not, look at the errors list. An error that was not delivered says why.
3. If nothing is wrong there either, look in the mailbox of the sender for a refusal that came back, and in the spam of the recipient.

"certificate verify failed" means that ErrorEngine does not trust the certificate of the mail server. Write in `MAIL_SERVER` the name the certificate is issued to, not an IP address. If the certificate comes from your company, see [Internal certificates](configuration.md#internal-certificates).

For Gmail and Microsoft 365, see [Email](notifications.md#email).

### Teams messages stopped arriving

The Office 365 connectors of Teams stopped working in May 2026. Create a Workflows webhook and write its URL in the channel, see [Channels](notifications.md#channels).

### "certificate verify failed" with an HTTP source or a webhook

The address has a certificate that ErrorEngine does not trust, usually one of your company. See [Internal certificates](configuration.md#internal-certificates).

### A red bar says that ErrorEngine is not checking some queries

Those queries have been due for more than 5 minutes, and their checks do not start or do not end. `logs/errorengine.log` says why. The disk may be full, or another program, such as an antivirus or a backup, may be holding the database of ErrorEngine. The bar goes away by itself when the checks start again.

### Dates or times are wrong

Set `TIMEZONE` in `.env`, for example to `Europe/Rome`, and restart ErrorEngine. The clock in the menu shows the time and the zone it uses.

### The query runs but finds no errors

1. **Test query** in the query form shows what the query returns now.
2. The query must be active, and inside its time window and its days.
3. If it returns several rows and only one error, the key fields have the same value in all of them. Choose other [key fields](queries.md#key-fields).

## Data

### How do I back up, or move to another computer?

One command copies the database while ErrorEngine runs, and another puts it back. See [Backup and restore](installation.md#backup-and-restore).

### How do I update?

Replace the files, make a backup and start ErrorEngine again. See [Updating](installation.md#updating).

### Can I export the errors?

The open ones, through the API: `GET /api/errors` returns them in JSON, see [API](api-reference.md). A notification email with many errors also attaches them in a CSV file. A history with export is [planned](ROADMAP.md).

## Security

### Can I open it to the Internet?

It is better not to. ErrorEngine has a single user and is made for the internal network. Use a VPN to reach it from outside.

### Are the database passwords encrypted?

Yes. The passwords and the tokens are encrypted, with a key that is kept outside the database. The rows that your queries return are not. See [Saved passwords and tokens](configuration.md#saved-passwords-and-tokens).

### What permissions does the database user need?

Only to read the tables of your queries. See [Statements that change data](configuration.md#statements-that-change-data).

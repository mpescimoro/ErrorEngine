# FAQ

## How it works

### How are errors detected?

ErrorEngine runs your query on a schedule. Each row it returns is an active error, identified by the key fields. A new row is notified once (then with reminders, if you turn them on); when the row no longer comes back, the error is resolved by itself. An active error shows its row as the latest check returned it: the other fields can change, a status for example, and it stays the same error.

### What about rows that come and go?

By default an error is resolved at the first check that does not return its row, and if the row comes back it is a new error, notified again. For data that comes and goes, set **Resolved after** in the query to more checks: the error is resolved only after that many checks in a row without it, and a row back before then is the same error, not notified again. Meanwhile it gets no reminders. A check that fails does not count.

### Is it real-time?

No, it checks on a schedule: from every minute to every 24 hours, with an interval that divides the day, so that every day has the same times, from **First run at**, the first check of the day: without a time window the checks run from it to midnight. One before the start of the window sets only the minutes; one after its end is refused, as the query would never run. The schedule follows `TIMEZONE`: when the clock changes, a query checked every hour or more often keeps its rhythm, and longer intervals keep their times of day, so a daily query at 08:00 stays at 08:00.

### Can I monitor several databases?

Yes: create one connection per database and choose it in each query.

### Do I need an email server?

No. Leave `MAIL_SERVER` empty in `.env` and choose notification channels (Teams, Slack, Telegram, webhook) in the queries. Email also works with any SMTP server, an internal relay or Microsoft 365, see [Email](configuration.md#email).

### What if a query cannot read its data?

The query shows **Failing** in the lists and the scheduler tries again at the next round, then after 1, 2, 4, 8 minutes and so on: never less often than the query's interval, and at least once an hour. A query saved again from its form, or run with **Run now**, does not wait. After `MONITOR_FAILURE_THRESHOLD` failed runs in a row (3 by default) an alert goes to `ERRORENGINE_ADMIN_EMAILS` (or to the query's recipients) and to the query's channels; a second message says when it works again.

### What if a notification cannot be delivered?

It depends on why. Only the recipients and channels that did not get it are tried again, after 1, 5, 15 and 60 minutes, then every hour.

A mail server or a channel that is down is waited for, and so is a mail server that asks to try later. The error shows **Delivery pending**, and the notification goes out at the first attempt that works. If the error closes before then, it is not sent: there is nothing left to look at. The same goes for email settings that do not work, such as a wrong password: **Send test email** in **Settings** shows why.

An address that the mail server refuses, because it does not exist for example, is given up after 5 attempts (`NOTIFY_ATTEMPTS`). A channel whose address no longer exists is given up at once. The error stays among the active ones and shows **Not delivered**, to whom and why, and an alert goes to `ERRORENGINE_ADMIN_EMAILS` and to the channels of the query that work. The errors page lists these errors with its filter, and the dashboard counts them.

ErrorEngine sees only the refusals given while it sends. Microsoft 365, and the mail servers that check the addresses later, send them back as emails: look in the mailbox of the sender.

### What does Resolve do?

It closes the error by hand. If the query still returns that row, at the next check it comes back as a new error and is notified again: resolve an error when its cause is fixed. Errors the query no longer returns are resolved by themselves.

### What do Assign and Ignore do?

**Assign** records who is on an error: the name shows in the errors list and on the page of the query, and the reminders stop. **Ignore** takes an error out of the list and of the counts, and nothing is sent for it: the errors page shows the ignored ones in a view of their own, where **Stop ignoring** brings one back. Both last as long as the error: if it resolves and comes back, it is a new error, and is notified. Scripts set them through the [API](api-reference.md).

### How do I stop the notifications during planned work?

With **Pause notifications** on the Dashboard, for up to 3 days, or through the [API](api-reference.md), which a script can call around the work. The checks go on, and nothing is sent: neither the notifications of the errors found, which show **Not sent: notifications paused**, nor the reminders, nor the alerts about the sources. A bar on every page says until when, with **Resume now**. At the end the errors still open go out, within a minute; those notified before the pause are not sent again, and those resolved during it are not sent. A source that still fails after the pause gets its alert at the next failure; one alerted as failing that works again during the pause gets its recovery alert at the first check after it.

---

## Troubleshooting

### ErrorEngine does not start

Look at the console or at `logs/errorengine.log`: it stops right away and says why.

- "The dependencies are not all installed": the reason is in the lines above it. A database driver that your system does not support can be left out, see [Database drivers](configuration.md#database-drivers).
- "ERRORENGINE_ENCRYPTION_KEY is missing": the key is no longer in `.env`. Put it back from its copy, see [Saved passwords and tokens](configuration.md#saved-passwords-and-tokens).
- "Cannot listen": the port is taken, often by ErrorEngine itself, already running as a service or a scheduled task. Otherwise `ERRORENGINE_PORT` chooses another port.

### Other computers cannot open it

Only the computer ErrorEngine runs on reaches it, unless you say otherwise: see [From other computers](installation.md#from-other-computers).

### Nobody can sign in

The sign-in page says what is wrong:

- There is no password yet, or nobody remembers it: one command chooses a new one, see [Sign-in](configuration.md#sign-in). Without a password scripts with the API token are refused too.
- After 5 wrong passwords in a row from the same address, that address waits a minute. Behind a reverse proxy without `ERRORENGINE_TRUSTED_PROXY`, the wait applies to everyone.
- With `ERRORENGINE_HTTPS=true`, open ErrorEngine with `https://`.

### A database is missing from the connection form, or IBM i does not connect

**Settings** shows the drivers that are ready, under **Database connections**, and what the others need: see [Database drivers](configuration.md#database-drivers), and for IBM i its [own page](ibmi-driver.md).

### Emails are not sent

1. **Settings** shows how emails go out; **Send test email** tries it and shows the error
2. Check the email settings in `.env`, see [Email](configuration.md#email)
3. "certificate verify failed": the SMTP server certificate is checked. Put in `MAIL_SERVER` the name the certificate is issued to, not an IP address; for an internal server with its own certificate, set `MAIL_CA_FILE` to its CA (PEM file)
4. Microsoft 365: SMTP with a password is turned off by default from the end of December 2026. Send through Microsoft Graph instead, see [Microsoft 365](configuration.md#microsoft-365)
5. Gmail: use an app password, which needs 2-Step Verification
6. Look at the errors page and at `logs/errorengine.log`, which has one line per delivery attempt: see [What if a notification cannot be delivered?](#what-if-a-notification-cannot-be-delivered)

### A red bar says that ErrorEngine is not checking some queries

They have been due for more than 5 minutes, and their checks do not start or do not end. The reason is in `logs/errorengine.log`: the disk may be full, or another program, such as an antivirus or a backup, may hold the database of ErrorEngine. The bar goes away when the checks come again, without a restart. `/api/health` answers 503 meanwhile, and an alert goes to `ERRORENGINE_ADMIN_EMAILS` and to the channels of those queries.

### Teams messages stopped arriving

Office 365 connectors stopped working in May 2026. In Teams open Workflows, create a flow from the template "Send webhook alerts to a channel" and put its URL in the channel, see [Notification channels](configuration.md#notification-channels).

### Dates or times are wrong

Set `TIMEZONE` (e.g. `Europe/Rome`) in `.env` and restart.

### The query runs but finds no errors

1. **Test query** in the query form shows what the query returns
2. Check the **key fields**: they must be columns of the query, and rows with the same values in them are one error. **Test query** says when that happens
3. Check that the query is active and inside its time window and days

---

## Data

### How do I back up, or move to another computer?

`.\start.bat --backup`, or `bash start.sh --backup`, copies the database while ErrorEngine runs; keep `.env` too, in another place. `--restore` puts the copy back, there or on another computer: see [Backup and restore](installation.md#backup-and-restore).

### How do I update?

Replace the files, make a backup, start: see [Updating](installation.md#updating).

### Where are the logs?

- **Logs** in the menu: every run of every query
- `logs/errorengine.log`: the server log, a new file every 10 MB with the last 5 kept; **Settings** shows where it is and how much space it takes

### Can I export the errors?

The active ones, through the API: `GET /api/errors`, see [API](api-reference.md). A notification email with more errors than `EMAIL_MAX_ROWS` attaches them all in a CSV file. Exporting the resolved ones is planned, see the [roadmap](ROADMAP.md).

---

## Security

### Can I expose it to the Internet?

Better not. It has a single-user login, but keep it on the internal network or behind a VPN, with HTTPS.

### Are database passwords encrypted?

Yes, with `ERRORENGINE_ENCRYPTION_KEY`, which is in `.env`: the passwords of the connections and the secrets of the HTTP sources and of the channels. The database can then be kept apart from the instance, see [Saved passwords and tokens](configuration.md#saved-passwords-and-tokens).

### What permissions does the database user need?

Read-only is enough, and recommended: ErrorEngine runs the query you write.

# Configuration

Settings live in `.env`, in the folder of ErrorEngine. The first start makes it from `.env.example`, which has the ones most installations need, and fills in the password, the key and the time zone. With Docker they go in `compose.override.yaml` instead, see [Docker](installation.md#docker). All of them are listed below, with their defaults. Restart ErrorEngine after a change.

## Settings

| Variable | Default | Purpose |
|----------|---------|---------|
| `ERRORENGINE_PASSWORD_HASH` | — | **Required.** Hash of the password, which the first start asks for, see [Sign-in](#sign-in) |
| `ERRORENGINE_ENCRYPTION_KEY` | — | **Required.** Key that encrypts the passwords and tokens saved in the database, which the first start generates, see [Saved passwords and tokens](#saved-passwords-and-tokens) |
| `DATABASE_URL` | `instance/errorengine.db` | Where the database is: `sqlite:///` and the full path of the file, on a disk of this machine, see [Saved passwords and tokens](#saved-passwords-and-tokens) |
| `ERRORENGINE_USER` | `admin` | User name |
| `ERRORENGINE_SESSION_HOURS` | `12` | Hours without doing anything before the session expires: what a page asks by itself, every 30 seconds, does not count |
| `ERRORENGINE_API_TOKEN` | — | Token of at least 32 characters for scripts that call the [API](api-reference.md) |
| `ERRORENGINE_HOST` | `127.0.0.1` | Address the server listens on. With the default only this computer reaches it; `0.0.0.0` is every address of the machine, for the other computers too, see [From other computers](installation.md#from-other-computers) |
| `ERRORENGINE_PORT` | `5000` | Port the server listens on |
| `ERRORENGINE_THREADS` | `4` | Requests the server handles at the same time: raise it if pages wait while **Run now** or **Test query** run slow queries |
| `ERRORENGINE_HTTPS` | `false` | `true` when users open ErrorEngine with `https://`, through a reverse proxy: the session cookie travels only over HTTPS. With `true`, the sign-in works only from `https://` addresses and from `localhost` or `127.0.0.1`; elsewhere the sign-in page says so. See [From other computers](installation.md#from-other-computers) |
| `ERRORENGINE_TRUSTED_PROXY` | — | Address of the reverse proxy, e.g. `127.0.0.1`. From it alone, the client address, the host and `https` come from the `X-Forwarded-For`, `X-Forwarded-Host` and `X-Forwarded-Proto` headers; from anyone else they are dropped. `*` trusts every address: only if nothing but the proxy can reach ErrorEngine |
| `TIMEZONE` | `UTC` | Time zone of dates, schedules and statistics, e.g. `Europe/Rome`: the first start writes the one of the computer. A name that does not exist means UTC, and the log says so at startup |
| `MAIL_SERVER` | — | SMTP server. Empty: email is off and notifications go only to the channels, see [Email](#email) |
| `MAIL_SECURITY` | `starttls` | `starttls`, `ssl` (the default on port 465) or `none`, only for a relay without login on the internal network |
| `MAIL_PORT` | `587` | SMTP port; `465` with `ssl`, `25` with `none` |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | — | SMTP account. Without a user name there is no login (relay) |
| `MAIL_DEFAULT_SENDER` | `MAIL_USERNAME` | Address the emails are sent from |
| `M365_TENANT_ID`, `M365_CLIENT_ID` | — | Microsoft 365 through Graph: directory (tenant) ID and application (client) ID, see [Microsoft 365](#microsoft-365) |
| `M365_CLIENT_SECRET` | — | Client secret of that application |
| `MAIL_TIMEOUT_SECONDS` | `30` | Maximum wait for the email server |
| `MAIL_CA_FILE` | — | CA, or certificate, of an internal SMTP server (PEM). The certificate is always checked |
| `EMAIL_MAX_ROWS` | `100` | Most errors listed in a notification email. Beyond, the email lists the first ones, in the order of the query, says how many more there are and attaches them all in a CSV file named after the query, up to 2 MB (beyond, they are all on the dashboard); the subject and the count give the total. `0`: all of them. A value longer than 2,000 characters is cut in the email, and whole in the file |
| `CSV_SEPARATOR` | `,` | Separator of the values in that CSV file: `,` or `;`, what Excel expects where the comma is the decimal separator, as in Italy; with `;` the decimal numbers are written with the comma, `1,5`. A text that starts with `=`, `+`, `-` or `@`, or has one after a separator or a new line, gets a `'` in front of it, so that spreadsheet programs do not run it as a formula |
| `DB_CONNECT_TIMEOUT_SECONDS` | `15` | Maximum wait to connect to a monitored database |
| `DB_QUERY_TIMEOUT_SECONDS` | `300` | Maximum duration of a query, and of the whole answer of an HTTP source |
| `MAX_ROWS` | `10000` | Most rows a query, or an HTTP source, may return. Beyond, the check fails as when the source cannot be read: no error is created or resolved, and the log of the check and the alert of `MONITOR_FAILURE_THRESHOLD` give the reason. `0`: no limit |
| `ERRORENGINE_JAVA_HOME` | — | Folder of the Java to use for IBM i, the one that contains `bin`: only if ErrorEngine does not find it by itself, or to choose another one, see [IBM i](ibmi-driver.md) |
| `HTTP_TIMEOUT_SECONDS` | `30` | Maximum wait for an answer of HTTP sources, webhooks, Telegram, Teams and Slack, and between two pieces of it |
| `HTTP_MAX_MB` | `50` | Largest answer of an HTTP source, in MB, once decompressed. Beyond, the check fails, as past `MAX_ROWS`. `0`: no limit |
| `SCHEDULER_MAX_WORKERS` | `4` | Queries run in parallel |
| `NOTIFY_ATTEMPTS` | `5` | Attempts for an address that refuses a notification, or a channel that takes it and never says how it went: the first, then after 1, 5, 15 and 60 minutes, and every 60 minutes beyond the fifth (with `10`, the last comes about 6 hours 20 minutes after the first). Then that address or channel is given up: the error stays active and shows **Not delivered**, and an alert goes out. `1`: no retries, for anybody. A server that is down, or asks to try later, and email settings that do not work, are waited for: one attempt an hour, for as long as the error is open |
| `MONITOR_FAILURE_THRESHOLD` | `3` | Alert after this many failed runs in a row (`0`: no alert). After a failure the query is tried again at the next round, then after 1, 2, 4, 8 minutes and so on, never less often than its interval and at least once an hour: with `3` the alert comes about 2 minutes after the first failure |
| `ERRORENGINE_ADMIN_EMAILS` | — | Who gets the alerts about ErrorEngine itself, comma-separated: a query that keeps failing, one that is not checked, a notification that does not arrive. If empty, the query's recipients, with routing on also its default recipients |
| `LOG_RETENTION_DAYS` | `30` | Days run logs are kept |
| `EMAIL_LOG_RETENTION_DAYS` | `90` | Days email logs are kept |
| `RESOLVED_ERRORS_RETENTION_DAYS` | `60` | Days resolved errors are kept |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

A setting that takes a number but holds something else, or a number out of its range (a wait of `0` seconds, a session of `0` hours), stops ErrorEngine at startup, and the log names it with its range.

## Sign-in

ErrorEngine has a single user, `admin` unless `ERRORENGINE_USER` says otherwise. The first start asks for its password, and saves only its hash in `.env`.

To choose a new one, also when the old one is forgotten, run this in a terminal and then restart ErrorEngine:

| On | Command |
|----|---------|
| Windows | `.\start.bat --set-password` |
| Linux, macOS | `bash start.sh --set-password` |
| Docker | `docker compose run --rm errorengine --set-password` |

A service does not wait for an answer: without a password it checks the queries, but nobody can sign in, and the sign-in page says so.

A session ends after `ERRORENGINE_SESSION_HOURS` without opening a page or changing something; a page left open does not keep it alive. **Sign out** ends it in every browser, and so does a restart of ErrorEngine: after one, sign in again.

After 5 wrong passwords in a row from the same address, that address waits a minute before the next try. Behind a reverse proxy, set `ERRORENGINE_TRUSTED_PROXY`: otherwise every attempt seems to come from the proxy, and the wait applies to everyone.

Scripts call the API with `Authorization: Bearer` and the token of `ERRORENGINE_API_TOKEN`: a random text of at least 32 characters, that a password manager can make. A shorter one is refused, and the log says so at startup. The token can read, and change only what the [API reference](api-reference.md) lists: running and testing what is saved, resolving errors. Only `/api/health` needs no login.

## Saved passwords and tokens

The passwords of the connections and the secrets of the HTTP sources and of the channels (tokens, keys, headers, the addresses of webhooks, Teams and Slack) are saved in the database encrypted with `ERRORENGINE_ENCRYPTION_KEY`. The key is in `.env`, with the other secrets of the instance, such as `MAIL_PASSWORD` and `ERRORENGINE_API_TOKEN`: the database can then be kept apart from the instance, and a copy of it without the key does not reveal them. The first start of a new installation generates the key: save a copy of it apart, in a password manager, as without it the saved passwords cannot be read. Where the database is already there ErrorEngine does not start without its key, and the log says so: a new one could not read what the old one encrypted.

- **Where the database is.** By default in `instance/`, inside the folder of ErrorEngine: a copy of the folder takes it together with `.env`. To keep it apart, set `DATABASE_URL` to `sqlite:///` followed by the full path of the file, in another folder or on another disk of the same machine, with its own permissions and backups: `sqlite:////var/lib/errorengine/errorengine.db`, `sqlite:///D:/ErrorEngine-data/errorengine.db`. Not on a network share, where SQLite in WAL mode does not work. A database server such as PostgreSQL, for a database on another machine, is not supported.
- **A key lost or changed by mistake.** ErrorEngine starts anyway: the log names the connections, queries and channels whose passwords it cannot read, and each of them says so when it is used. Put the right key back, or type those passwords and tokens again in their forms.
- **Changing the key.** When someone else may have read it, run `.\start.bat --change-key` (`bash start.sh --change-key`, or `docker compose run --rm errorengine --change-key`), then restart ErrorEngine. The new key goes in `.env` in front of the old one, `new,old`: ErrorEngine encrypts everything again with the new one, rebuilds the database file without the old values, and the log says when the old one can be removed. The rebuild needs free disk space of about twice the database, half of it in the temporary folder of the system: if it fails, the log says how much space to free, and ErrorEngine tries again at every start. A backup of the database can be read only with the key of its time: keep an old key as long as the backups made with it.
- **In the forms.** What is saved is not shown. A password, token or address left empty stays as it is, for the same server only: with another host, port or scheme in the address, the form asks to type it again. Authentication **None** removes the token of an HTTP source. The values of the saved headers are shown as `(saved)`: left so they stay, and a line removed removes its header. The URL of an HTTP source is saved and shown in clear: a key or a password goes in **Token, key or password**, or in the headers. One with a user name and a password in it is refused. A secret typed as ErrorEngine saves it, encrypted (copied from a backup, say), is refused: saved so, it would be decrypted and sent to the server of the form, whatever server it was typed for.
- **Redirects.** HTTP sources and webhooks do not follow them, as they would take the token and headers to another server: a redirect is an error that names the address to put in the URL.
- **Addresses not called.** HTTP sources, webhooks, Teams and Slack do not call link-local addresses (`169.254.0.0/16`, `fe80::/10`) and the other metadata services of cloud servers (`100.100.100.200`, `fd00:ec2::254`): there the metadata service gives the credentials of the machine, which a source would show. The check covers the names that lead there too. This computer (`localhost`) and the private networks stay allowed.

## Email

ErrorEngine sends email through an SMTP server or through Microsoft 365. With neither configured, email is off: notifications go only to the channels (Teams, Slack, Telegram, webhook). **Settings** shows how emails go out, and **Send test email** tries it.

### SMTP server

`MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME` and `MAIL_PASSWORD` work with any provider: your own mail server, Gmail (it needs an app password, which needs 2-Step Verification) or services such as Amazon SES, Brevo or Mailgun. The connection uses STARTTLS (port 587), or SSL when `MAIL_PORT` is 465 or `MAIL_SECURITY=ssl`; the server certificate is always checked (`MAIL_CA_FILE` for an internal CA).

### Relay without login

Leave `MAIL_USERNAME` empty and set `MAIL_DEFAULT_SENDER`: ErrorEngine connects without signing in. That is what an internal relay expects, or a Microsoft 365 connector that recognizes your server by its IP address (`MAIL_SERVER` is then your domain's MX endpoint, `…mail.protection.outlook.com`, with `MAIL_PORT=25`). If the relay does not support encryption, `MAIL_SECURITY=none` sends in clear text: use it only on the internal network. With a user name set, ErrorEngine never sends the password unencrypted.

### Microsoft 365

Microsoft turns off SMTP with a password by default at the end of December 2026. ErrorEngine can send through Microsoft Graph instead, with an application registered in Microsoft Entra ID: no mailbox password, and SMTP AUTH can stay off. In the Microsoft Entra admin center:

1. *App registrations* → *New registration*: any name, accounts in this organizational directory only
2. *API permissions* → *Add a permission* → *Microsoft Graph* → *Application permissions* → `Mail.Send`, then *Grant admin consent*
3. *Certificates & secrets* → *New client secret*, and copy its value

Then in `.env`:

```
M365_TENANT_ID=<Directory (tenant) ID, from the app's Overview>
M365_CLIENT_ID=<Application (client) ID>
M365_CLIENT_SECRET=<the secret's value>
MAIL_DEFAULT_SENDER=alerts@yourcompany.com
```

With these set, ErrorEngine sends through Graph from `MAIL_DEFAULT_SENDER` and does not use the SMTP settings. `Mail.Send` allows sending as any mailbox of the organization: limit the application to the sender mailbox in Exchange Online (RBAC for Applications). The secret expires: put a new one in `.env` before its expiry date.

Graph takes the email without saying which addresses do not exist: those come back later as emails to `MAIL_DEFAULT_SENDER`, while ErrorEngine counts them as reached. Look in that mailbox now and then.

## Database drivers

All of them are installed, except `ibm_db`, which takes 135 MB and works only with a DB2 Connect license. **Settings** says which ones are ready, and what the others need.

To choose the ones to install:

1. Copy `requirements-drivers.txt` as `requirements-override.txt`, in the same folder
2. In the copy, delete the lines of the drivers you do not need. For `ibm_db`, take away the `#` in front of its line
3. Start ErrorEngine with `start.bat` or `start.sh`, which install them, or with `docker compose up -d`. Where it runs as a service, `.\start.bat --backup` or `bash start.sh --backup` installs them and stops; then restart the service

From then on your file is used in place of the other one, and an update does not touch it. To add a driver later, put its line back in the same way. One already installed stays until you delete the `venv` folder, which the next start makes again.

| Database | Library | Port | Notes |
|----------|---------|------|-------|
| SQLite | built in | | Full path of the file |
| Oracle | `oracledb` | 1521 | Thin mode: no Oracle Client needed |
| PostgreSQL | `psycopg[binary]` | 5432 | |
| MySQL / MariaDB | `PyMySQL` | 3306 | |
| SQL Server | `pymssql` | 1433 | |
| IBM i (AS/400) | `JPype1` + JT400 | | Needs Java 11+ and `lib/jt400.jar`, see [IBM i driver](ibmi-driver.md). JT400 connects to the host servers of IBM i on their own ports. A `;` in the host, database or user is refused |
| AS/400 (DB2) | `ibm_db` | 446 | Not installed by default, see above. DRDA: needs a DB2 Connect license. A `;` in the host, database or user is refused, and a password containing one does not work: use **IBM i (AS/400)** |

**Port** is the one used when the connection leaves it empty.

Use read-only database users: ErrorEngine runs the query you write. Without **Allow statements that change data** in the connection, a query with INSERT, UPDATE, DELETE, a procedure with EXEC or CALL, a statement that starts with a name, as `dbo.CleanUp` or `[dbo].[CleanUp]`, and the like is refused. The check reads the query as the database of the connection does: the `$$` and `E'...'` text of PostgreSQL, and its `\'` where `standard_conforming_strings` is off; the `\'`, the `#` comments, the `"..."` text and the code in `/*! */` of MySQL and MariaDB, as the `sql_mode` of the session says; the `q'[...]'` text of Oracle; the `[...]` names of SQL Server. A string, name or comment left open is refused, as is a `--` or `#` comment broken by a carriage return alone, or by another line break: SQL Server and PostgreSQL end the comment there, MySQL and SQLite do not. So is a comment inside a `/*! */` of MySQL and MariaDB: depending on its version, the server ends it past the `*/`. Below the check:

- **PostgreSQL** runs the query in a read-only transaction, as one statement, also through PgBouncer in transaction mode: the database refuses a change that gets past the check, such as a function that writes, and the query fails with the reason. A query with a second statement fails. A function that opens a connection of its own, as those of `dblink` do, writes outside that transaction: a user that cannot call them stops it.
- **MySQL / MariaDB** runs it in a read-only transaction, as one statement: the server refuses a change to a table, from a function too. Not `CREATE`, `DROP` and the like, which end the transaction, nor `SELECT ... INTO OUTFILE`, which writes a file on the server: the check refuses them, and a user without the privileges for them, `FILE` included, stops them on the server, as `secure_file_priv` does for the files.
- **SQL Server**, where the `;` between statements can be left out: `BEGIN`, `COMMIT`, `ROLLBACK`, `KILL`, `SHUTDOWN`, `BACKUP`, `DBCC` and the like are refused wherever they are. `DECLARE`, `SET NOCOUNT`, `SET DATEFORMAT` and `SET TRANSACTION ISOLATION LEVEL`, as SQL Server queries often start, do not count.
- **Oracle** and **SQL Server** roll back what gets past the check.
- **SQLite** refuses what changes data, temporary tables too, and attaches no other file.
- **IBM i (AS/400)**, which saves each statement as it runs: the driver sends only the statements that start with SELECT, WITH or VALUES. A SELECT can still call a function that acts: `SELECT QSYS2.QCMDEXC('...') FROM SYSIBM.SYSDUMMY1` runs a CL command. **AS/400 (DB2)** also saves each statement as it runs, with the check alone above it. On both, a user profile without the authority stops what the check does not.

With **Allow statements that change data**, each save of the query asks to confirm, and what the query changes is saved, at every check and when you test it. The check stops mistakes, not someone set on getting around it, as with a function that writes, called from a SELECT: a database user that can only read stops both.

## Log

`logs/errorengine.log` is the log of the server: a new file every 10 MB, the last 5 kept. **Settings** shows where it is and how much space it takes. The console, when there is one, shows the same lines.

## Outgoing proxy

HTTP sources, webhooks, Teams, Slack, Telegram and Microsoft 365 go through the proxy in `HTTPS_PROXY` (`HTTP_PROXY` for `http://` addresses), in `.env` or in the environment; `NO_PROXY` lists the hosts to reach directly, such as the servers of the internal network. Email by SMTP and the databases do not use it.

## External monitoring

`GET /api/health`, which a monitor on another computer reaches as the users do ([From other computers](installation.md#from-other-computers)), answers 200 (`healthy`; `degraded` when some queries cannot read their source; `busy` when a query has waited more than a minute for a free thread, and the log says which queries hold them: check those, or raise `SCHEDULER_MAX_WORKERS`) or 503 when the internal database or the scheduler is not working, or when a query has been due for more than 5 minutes and is not checked, as when the disk is full.

## Notification channels

**Notification channels** → **New channel**, then tick the channel in the query form.

| Type | Settings |
|------|----------|
| Webhook | URL, POST or PUT, optional headers (JSON) |
| Telegram | Bot token and chat ID |
| Teams | URL of a Workflows webhook: in Teams open Workflows, template "Send webhook alerts to a channel", choose team and channel, save and copy the URL. Office 365 connectors stopped working in May 2026: replace their URLs |
| Slack | URL of an Incoming Webhook: create a Slack app, turn on Incoming Webhooks, **Add New Webhook to Workspace**, choose the channel and copy the URL. The values of the errors arrive as plain text, so a `*` or a `<...>` in them does not format or mention |

A webhook receives JSON:

| Field | Content |
|-------|---------|
| `event` | `errors_detected`, `errors_reminder` (errors already notified and still active), and the alerts about ErrorEngine itself: `monitor_failed`, `monitor_late` (some queries are not checked), `monitor_recovered` (after one of the two), `monitor_undelivered` (an address or a channel does not get the notifications) |
| `timestamp` | When it was sent, in UTC: `2026-11-13T17:00:00Z` |
| `query` | `id`, `name`, `description`. In `monitor_late` and in its `monitor_recovered`, which are about more than one query, the `id` is `null` |
| `errors_count`, `errors` | For errors: how many, and the rows (up to 50) |
| `error_ids` | For errors: the id of each of those rows, in the same order. An error keeps its id in reminders and retries, and [`POST /api/errors/{id}/resolve`](api-reference.md) takes it; one that is resolved and comes back gets a new id |
| `title`, `message` | For `monitor_` events |

The values of the rows are the same from every database: numbers as numbers in one form (`12.000` is `12`, `1.500` is `1.5`; one that would lose digits, as a long DECIMAL, as text), dates and times in ISO 8601 (`2026-11-27T10:00:00`), the rest as text.

Every channel of the query receives every error; with conditional routing, those of the rules that name it ([Routing rules](routing-rules.md)).

## Maintenance

Every day at 03:00 (server time) ErrorEngine deletes the run logs, email logs and resolved errors older than the retention settings. **Settings** → **Run cleanup now** deletes all of them at once; active errors are kept.

The database is copied while ErrorEngine runs, and put back, with one command: see [Backup and restore](installation.md#backup-and-restore).

## Security

- Keep ErrorEngine on the internal network or behind a VPN, with HTTPS.
- Passwords, tokens and channel addresses are saved encrypted: see [Saved passwords and tokens](#saved-passwords-and-tokens).
- On Linux and macOS the files ErrorEngine creates, database and logs included, can be read only by the account that runs it; at every start the log names `.env` and the database files when other users can read them, with the `chmod` that closes them. A program that reads the logs with another account needs to be given access to them.
- On Windows the permissions of the folders decide. A folder created under `C:\` usually lets every user read it and create files in it: someone could add a `.py` file that ErrorEngine runs with its account, or change `.env`. The commands that [start it with the computer](installation.md#start-it-with-the-computer) leave its folder to SYSTEM and to the administrators. Where it runs with another account, give the folder to that one too, from a command prompt or PowerShell opened as administrator:

  ```
  icacls C:\ErrorEngine /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "DOMAIN\account:(OI)(CI)M"
  ```

  `*S-1-5-18` is SYSTEM and `*S-1-5-32-544` the administrators, in every language of Windows; `DOMAIN\account` is the account that runs ErrorEngine. The same for the folder of the database, if it is apart. `icacls C:\ErrorEngine` then shows the result.
- Use read-only database users.
- The forms and the requests of the pages that change something carry a CSRF token: a page of another site, or of the same host on another port, cannot use the session of whoever is signed in.
- The responses tell the browser not to show ErrorEngine in a frame of another page, not to guess the type of a file and not to give the page address to other sites.

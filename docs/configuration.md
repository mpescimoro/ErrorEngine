# Configuration

The settings are in `.env`, in the folder of ErrorEngine. The first start creates the file and fills in the password, the key and the time zone. With Docker the settings go in `compose.override.yaml` instead, see [Docker](installation.md#docker). Restart ErrorEngine after a change.

A setting that is not valid, such as a number out of its range, stops ErrorEngine at startup with a message that names it. Only `TIMEZONE` and `LOG_LEVEL` do not: with a wrong one ErrorEngine uses the default, and the log says so.

## Settings

Only the first two settings are required, and the first start writes both. The others are optional: to use one, add its line to `.env`.

### Access

| Variable | Default | Purpose |
|----------|---------|---------|
| `ERRORENGINE_PASSWORD_HASH` | — | Hash of the password, see [Sign-in](#sign-in) |
| `ERRORENGINE_ENCRYPTION_KEY` | — | Key of the [saved passwords and tokens](#saved-passwords-and-tokens) |
| `ERRORENGINE_USER` | `admin` | User name |
| `ERRORENGINE_SESSION_HOURS` | `12` | Hours without activity after which a session ends |
| `ERRORENGINE_API_TOKEN` | — | Token for the scripts that call the [API](api-reference.md), at least 32 characters |
| `ERRORENGINE_HOST` | `127.0.0.1` | Address the server listens on, see [From other computers](installation.md#from-other-computers) |
| `ERRORENGINE_PORT` | `5000` | Port the server listens on |
| `ERRORENGINE_HTTPS` | `false` | `true` when users open ErrorEngine with `https://`, see [With HTTPS](installation.md#with-https) |
| `ERRORENGINE_TRUSTED_PROXY` | — | Address of the reverse proxy, see [With HTTPS](installation.md#with-https) |
| `ERRORENGINE_THREADS` | `4` | Requests handled at the same time. Raise it if many people use the pages together |

### Time and data

| Variable | Default | Purpose |
|----------|---------|---------|
| `TIMEZONE` | `UTC` | Time zone of dates, schedules and statistics, such as `Europe/Rome`. The first start writes the one of the computer |
| `DATABASE_URL` | `instance/errorengine.db` | Where the database is, see [Moving the database](#moving-the-database) |
| `LOG_RETENTION_DAYS` | `30` | Days the run logs are kept |
| `EMAIL_LOG_RETENTION_DAYS` | `90` | Days the email logs are kept |
| `RESOLVED_ERRORS_RETENTION_DAYS` | `60` | Days the resolved errors are kept |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

### Sources

| Variable | Default | Purpose |
|----------|---------|---------|
| `SCHEDULER_MAX_WORKERS` | `4` | Queries that run at the same time |
| `DB_CONNECT_TIMEOUT_SECONDS` | `15` | Longest wait to connect to a database |
| `DB_QUERY_TIMEOUT_SECONDS` | `300` | Longest duration of a query, and of the whole answer of an HTTP source |
| `HTTP_TIMEOUT_SECONDS` | `30` | Longest silence of an HTTP source or of a channel |
| `HTTP_MAX_MB` | `50` | Largest answer of an HTTP source, in MB. `0` means no limit |
| `MAX_ROWS` | `10000` | Most rows a query or an HTTP source can return. `0` means no limit |
| `ERRORENGINE_JAVA_HOME` | — | Folder of the Java for IBM i, only if [ErrorEngine does not find it](ibmi-driver.md#if-something-does-not-work) |

A check that goes past one of these limits fails, and the run log says which one. No error is created or resolved.

### Email

[Email](notifications.md#email) says which of these to use for your provider.

| Variable | Default | Purpose |
|----------|---------|---------|
| `MAIL_SERVER` | — | SMTP server. When it is empty, email is off |
| `MAIL_PORT` | `587` | Port of the server. The default is `465` with `ssl` and `25` with `none` |
| `MAIL_SECURITY` | `starttls` | `starttls`, `ssl` or `none`. The default is `ssl` on port 465 |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | — | Account on the server. Leave both empty for a relay without login |
| `MAIL_DEFAULT_SENDER` | `MAIL_USERNAME` | Address the emails are sent from, with a name if you like: `ErrorEngine <alerts@example.com>` |
| `MAIL_CA_FILE` | — | Certificate of the CA of an internal server, see [Internal certificates](#internal-certificates) |
| `MAIL_TIMEOUT_SECONDS` | `30` | Longest wait for the email server |
| `M365_TENANT_ID`, `M365_CLIENT_ID` | — | Microsoft 365: directory (tenant) ID and application (client) ID |
| `M365_CLIENT_SECRET` | — | Microsoft 365: client secret of the application |
| `EMAIL_MAX_ROWS` | `100` | Most errors listed in one email. `0` lists them all |
| `CSV_SEPARATOR` | `,` | Separator of the CSV file attached to [long emails](notifications.md#long-emails), `,` or `;` |

### Notifications

| Variable | Default | Purpose |
|----------|---------|---------|
| `NOTIFY_ATTEMPTS` | `5` | Attempts for an address or a channel that [refuses a notification](notifications.md#when-a-notification-cannot-be-delivered) |
| `MONITOR_FAILURE_THRESHOLD` | `3` | Failed checks in a row before [the alert](notifications.md#alerts-about-errorengine-itself) that a query cannot read its source. `0` means no alert |
| `ERRORENGINE_ADMIN_EMAILS` | — | Addresses that get the alerts about ErrorEngine itself, separated by commas |
| `ERRORENGINE_URL` | — | Address where users open ErrorEngine, for the [links in the notifications](notifications.md#links-to-errorengine) |

## Sign-in

ErrorEngine has a single user, `admin` unless `ERRORENGINE_USER` says otherwise. The first start asks for the password and saves only its hash.

To choose a new password, even when nobody remembers the old one, run the command below in the folder of ErrorEngine, then restart ErrorEngine:

| On | Command |
|----|---------|
| Windows | `.\start.bat --set-password` |
| Linux, macOS | `bash start.sh --set-password` |
| Docker | `docker compose run --rm errorengine --set-password` |

A session ends after 12 hours in which nobody opens a page or changes anything (`ERRORENGINE_SESSION_HOURS`). **Sign out** ends it in every browser, and so does a restart.

After 5 wrong passwords in a row, the address they came from has to wait a minute.

### Scripts

Scripts call the [API](api-reference.md) with a token. Generate a random text of at least 32 characters, for example with a password manager, and write it in `ERRORENGINE_API_TOKEN`. A script with the token can read, and can do only what the API reference lists.

## Saved passwords and tokens

The passwords of the connections, and the secrets of the HTTP sources and of the channels, are saved in the database. They are encrypted with `ERRORENGINE_ENCRYPTION_KEY`, which the first start generates.

**Save a copy of the key in a password manager.** Without it, nobody can read those passwords any more.

Only these secrets are encrypted. The rows that your queries return, with any personal data in them, are not encrypted, in the database or in its backups.

### In the forms

A saved secret is never shown again. Leave its field empty to keep it, and leave `(saved)` as the value of a saved header. If you change the server of a connection or of an address, the form asks for the secret again: it goes only to the server it was typed for.

The URL of an HTTP source is saved and shown as it is, so write tokens and passwords in their own fields.

### If the key is lost

With a wrong key ErrorEngine starts, and the log names the connections, queries and channels whose secrets it cannot read. Put the right key back in `.env`, or type those secrets again in their forms.

With no key at all, it does not start. If you have no copy, the command of [Changing the key](#changing-the-key) writes a new one. Then type the secrets again in their forms.

### Changing the key

Change the key if somebody else may have read it. Run `.\start.bat --change-key` (`bash start.sh --change-key`, or `docker compose run --rm errorengine --change-key`), then restart ErrorEngine. It encrypts everything again with the new key, and the log says when you can remove the old one from `.env`.

This rewrites the database file and needs free disk space of about twice its size. If there is not enough, the log says so, and ErrorEngine tries again at the next start. Until then keep both keys in `.env`.

A backup can be read only with the key that was in use when it was made. Keep an old key for as long as you keep its backups.

### Moving the database

The database is in the same folder as `.env`, so a copy of the folder takes both the secrets and their key. To keep them apart, write the full path of the database file in `DATABASE_URL`, after `sqlite:///`:

```
DATABASE_URL=sqlite:///D:/ErrorEngine-data/errorengine.db
DATABASE_URL=sqlite:////var/lib/errorengine/errorengine.db
```

The file must be on a disk of the same computer, not on a network share. Database servers such as PostgreSQL are supported as sources, not for the database of ErrorEngine.

## Database drivers

The drivers of every database are installed, except `ibm_db`, which takes 135 MB and works only with a DB2 Connect license. **Settings** shows which drivers are ready, and what the others need.

| Database | Library | Port | Notes |
|----------|---------|------|-------|
| SQLite | built in | | Full path of the file |
| Oracle | `oracledb` | 1521 | No Oracle Client needed |
| PostgreSQL | `psycopg[binary]` | 5432 | |
| MySQL / MariaDB | `PyMySQL` | 3306 | |
| SQL Server | `pymssql` | 1433 | |
| IBM i (AS/400) | `JPype1` + JT400 | | Needs Java 11 or later and `lib/jt400.jar`, see [IBM i](ibmi-driver.md). No `;` in the host, the library or the user name |
| AS/400 (DB2) | `ibm_db` | 446 | Not installed by default. Needs a DB2 Connect license. No `;` in the host, the database, the user name or the password |

**Port** is the one used when the connection leaves it empty.

The tests of every version run on real PostgreSQL, MySQL and MariaDB servers. The other drivers are tested without a server.

### Choosing the drivers

1. Copy `requirements-drivers.txt` as `requirements-override.txt`, in the same folder.
2. In the copy, delete the lines of the drivers you do not need. For `ibm_db`, remove the `#` in front of its line.
3. Start ErrorEngine with `start.bat`, `start.sh` or `docker compose up -d`, which install them. Where it runs as a service, `.\start.bat --backup` or `bash start.sh --backup` installs them too: run it, then restart the service.

ErrorEngine uses your copy from then on, and an update does not touch it. A driver that is already installed stays until you delete the `venv` folder, which the next start creates again.

### Statements that change data

Give ErrorEngine a database user that can only read. It is the only complete protection.

ErrorEngine adds a protection of its own. It refuses a query that contains INSERT, UPDATE, DELETE, EXEC, CALL or any other statement that changes data, and the message names it. To run such a query on purpose, turn on **Allow statements that change data** in its connection. Each save of the query then asks for a confirmation, and the changes are kept at every check and at every test.

This check reads the text of the query, so it stops mistakes, not somebody who tries to get around it. Below the check, each database adds what it can:

- **PostgreSQL** runs the query in a read-only transaction, as a single statement, even through PgBouncer. The server refuses any change, except those of a function that opens a connection of its own, such as `dblink`.
- **MySQL / MariaDB** runs the query in a read-only transaction, as a single statement. The server refuses changes to the tables. It would accept `CREATE`, `DROP` and `SELECT ... INTO OUTFILE`, which only the check and the privileges of the user stop.
- **Oracle** and **SQL Server** undo what the query changed, when it ends. In a SQL Server query, `COMMIT`, `KILL`, `BACKUP` and similar words are refused wherever they are, because its statements need no `;` between them.
- **SQLite** opens the file in a mode that refuses every change.
- **IBM i (AS/400)** saves each statement as it runs. The driver sends only those that start with SELECT, WITH or VALUES, but a SELECT can still call a function that acts, such as `QSYS2.QCMDEXC`.
- **AS/400 (DB2)** saves each statement as it runs, and has only the check above.

### Encryption of the connections

PostgreSQL and MySQL connections are encrypted when the server offers TLS, without checking its certificate. With SQL Server only the sign-in is encrypted, unless the server asks for more. The connections to Oracle, IBM i and DB2 are not encrypted. Read a database over a network you trust, or through a VPN.

## Internal certificates

ErrorEngine checks the certificate of every HTTPS address and mail server. If yours come from the CA of your company, tell ErrorEngine to trust it, with a file in PEM format:

- `MAIL_CA_FILE` is the certificate of the CA, for the mail server.
- `REQUESTS_CA_BUNDLE` is the list of all the CAs to trust, for HTTP sources, channels and Microsoft 365. It replaces the usual list, so it must hold the public CAs too.

On Debian and Ubuntu, once the CA is installed in the system, that list is `/etc/ssl/certs/ca-certificates.crt`. Elsewhere, add your CA to the list that comes with ErrorEngine. On Linux and macOS:

```bash
cat "$(venv/bin/python -m certifi)" company-ca.pem > ca.pem
```

On Windows, in PowerShell:

```powershell
Get-Content (venv\Scripts\python -m certifi), company-ca.pem | Set-Content ca.pem
```

Then write the full path of `ca.pem` in `.env`, and restart ErrorEngine:

```
REQUESTS_CA_BUNDLE=C:\ErrorEngine\ca.pem
```

If the error becomes "Missing Authority Key Identifier", the certificate was made without that field, which Python requires from version 3.13. Have it issued again, or run ErrorEngine with Python 3.12.

## Outgoing proxy

HTTP sources, channels and Microsoft 365 go through the proxy in `HTTPS_PROXY`, or in `HTTP_PROXY` for `http://` addresses. `NO_PROXY` lists the hosts to reach directly, such as those of the internal network. Write them in `.env`, or in the environment. SMTP servers and databases are always reached directly.

## Addresses that are not called

Two rules keep the credentials safe when ErrorEngine calls an HTTP source, a webhook, Teams or Slack:

- It does not follow redirects, which would take the token and the headers to another server. The error names the new address, so that you can write it in the URL.
- It does not call link-local addresses (`169.254.0.0/16`, `fe80::/10`) and the other metadata services of cloud servers, which give the credentials of the machine to anyone who asks. `localhost` and the private networks are allowed.

## External monitoring

ErrorEngine cannot tell you that it is down. Let another monitor call `GET /api/health`, which needs no sign-in:

| Answer | Meaning |
|--------|---------|
| 200 `healthy` | Everything works |
| 200 `degraded` | Some queries cannot read their source |
| 200 `busy` | A query has waited more than a minute for its turn. The log names the slow ones: make them faster, or raise `SCHEDULER_MAX_WORKERS` |
| 503 | The database of ErrorEngine or its scheduler does not work, or a query that is due is not being checked |

A monitor on another computer reaches it as the users do, see [From other computers](installation.md#from-other-computers).

## Log and cleanup

`logs/errorengine.log` is the log of the server. A new file starts every 10 MB, and the last 5 are kept. **Settings** shows where it is and how much space it takes. The runs of the queries are in **Logs** in the menu.

Every day at 03:00, by the clock of the computer, ErrorEngine deletes the run logs, the email logs and the resolved errors that are older than [their settings](#time-and-data) say. **Run cleanup now** in **Settings** deletes all of them at once. Active errors are always kept.

## Security

- Keep ErrorEngine on the internal network or behind a VPN, and open it with [HTTPS](installation.md#with-https).
- Give it database users that can only read.
- On Linux and macOS, only the account that runs ErrorEngine can read the files it creates. At every start the log names `.env` and the database files if other users can read them, with the command that fixes it.
- On Windows the permissions of the folder decide. A folder created in `C:\` usually lets every user read it and add files to it. The commands that [start ErrorEngine with the computer](installation.md#start-it-with-the-computer) leave it to SYSTEM and to the administrators. If ErrorEngine runs with another account, give the folder to that one too, from a PowerShell opened as administrator:

  ```powershell
  icacls C:\ErrorEngine /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 'DOMAIN\account:(OI)(CI)M'
  ```

  The first two are SYSTEM and the administrators, in every language of Windows. Do the same for the folder of the database, if you moved it.
- The pages refuse requests that come from other sites, and other sites cannot show them in a frame.
- To report a vulnerability, see [SECURITY.md](../.github/SECURITY.md).

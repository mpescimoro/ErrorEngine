# Changelog

## 3.0.0

The public launch. Most of what it needed came with the versions from 2.6.1 to 2.6.11. This one makes the last corrections, and removes the code that nobody used or that was written twice.

**Check before upgrading.**
- The guides now install the branch `stable`, which is always the latest release, instead of `main`, where the work goes on. If you got ErrorEngine with git, run `git fetch` and then `git switch stable`. From then on `git pull` brings only the releases.
- An email subject with a format for the number, such as `{error_count:03d}`, is now sent as written. Use `{error_count}`.
- On PostgreSQL some unusual values have another form: `infinity`, `24:00`, composite values, and arrays of types such as `uuid`. If one of them is in the key fields of a query, its open errors come back once as new.
- `GET /api/stats/overview` no longer has `top_queries`.

**Changed**
- On a phone, the table of **Statistics** has a card for each query, like the lists of the other pages
- A query that changes data, or that starts with a misspelled word, is refused with a message that says what to do
- A wrong `MAIL_SECURITY`, or a `DATABASE_URL` that is not a SQLite file, stops ErrorEngine at startup with a line that names it, like the other settings
- `--change-key` writes a new key even when `.env` has none, for example because it was lost
- When a webhook refuses a message with a word or two, as Teams and Slack do, the list of the channels shows them
- In the forms, the last field of a card no longer leaves an empty space under it
- The guides, the messages and the comments in the code are easier to read
- The roadmap is now [What's next](docs/whats-next.md), with a list for each subject
- [CONTRIBUTING.md](.github/CONTRIBUTING.md) says how a version is released, and what is checked before
- For contributors: the program does the same in fewer lines, and the tests are about half of what they were

**Fixed**
- While the emails of a check went out, the other checks and the changes made in the pages waited for the database of ErrorEngine. With a slow mail server they could fail with `database is locked`
- **Statistics**: the lines of the chart were lower than the numbers they stand for
- A window closed, with what was typed in it, when a selection of text started inside it and ended outside
- While ErrorEngine was stopped, a button said `Unexpected token '<'` behind a reverse proxy, and other words that depended on the browser. Now it says that ErrorEngine does not answer
- The saved password of an Oracle connection over TLS could go through another server, with a proxy written after the service name. Now that change asks for the password again, like a change of the host
- On PostgreSQL, a date before the year 1 or after the year 9999 made the check fail. Now it shows as the server writes it
- **Next check**, on the dashboard, could name a query that was not going to run: one outside its time window that had missed its last check, or one whose connection is disabled
- With Microsoft 365, `MAIL_DEFAULT_SENDER` did not work with a name in it, such as `ErrorEngine <alerts@example.com>`. With SMTP, an accent in the name made the address unreadable
- A host, a database or a user name pasted with a space around it was saved with the space, and the connection failed
- A header without quotes around its value, such as `{"X-Version": 2}`, was saved, and then every request failed. Now the form says so
- `/api/health` could tell anybody the reason of a failure of its own. Now the reason is in the log
- A wrong `LOG_LEVEL` was ignored, and nothing said so. Now the log does
- The emails with many errors said that all of them are on the dashboard, where only their number is
- In Teams, in Slack and in some other messages, a single error was written as `1 new errors`
- The API and **Test the rules** put the columns of an error in alphabetical order. Now they keep the order of the query
- The menu did not show **Queries** as the open page on the pages of a query
- On a phone, **Settings** wrote the address of each connection in a column of one or two letters, and cut its first card
- A card or a button flickered when the pointer was on its lower edge

## 2.6.11

**Check before upgrading.** Nothing to do. An empty `ERRORENGINE_URL=` in your `.env` can stay.

**Changed**
- `ERRORENGINE_URL` is optional, so a new installation no longer writes it in `.env`. To have links in the notifications, add it by hand ([Links to ErrorEngine](docs/notifications.md#links-to-errorengine)). **Settings** shows it only when it is set
- The README and [SECURITY.md](.github/SECURITY.md) no longer rule out more than one user, which is in the [roadmap](docs/whats-next.md)

## 2.6.10

**Check before upgrading.** Nothing to do. If you wrote an email template of your own, the default one now fits a phone and has a link to ErrorEngine: compare the two.

**Added**
- Links to ErrorEngine in the emails, in the channels and in the alerts, once `ERRORENGINE_URL` says the address of its pages ([Links to ErrorEngine](docs/notifications.md#links-to-errorengine))
- **Test source** in the query form reads an HTTP address before saving, as **Test query** does with SQL
- If the session ends while you fill in a form, what you typed is back after the sign-in. Passwords and tokens are not kept
- On a phone, the rows of the lists are cards with their values and their buttons, and the dashboard starts with the queries that have problems
- With Docker, `host.docker.internal` is the computer that runs it, also on Linux
- Two new guides, [Queries](docs/queries.md) and [Notifications](docs/notifications.md), and [SECURITY.md](.github/SECURITY.md) to report a vulnerability in private

**Changed**
- All the guides are written again. They explain HTTP sources, schedules, certificates of your company, databases on the computer that runs Docker, and which connections are encrypted
- The buttons of a table stay in sight, at the right edge, also when the table is wider than the window
- The clock in the menu and the query form show the time zone of ErrorEngine. The clock had the time of the browser
- The default email fits a phone, with each error as the list of its fields
- **Errors** names the queries that cannot read their source, instead of saying that there are no errors
- The result of an action shows at the bottom of the page after it reloads, and stays longer if something went wrong
- Teams says how many errors are not in the message
- An address that does not exist opens a page with the menu

**Fixed**
- Some texts were too light to read easily. All of them now have the contrast that the WCAG 2.2 guidelines ask for (AA)
- With the keyboard, the focus went out of the open windows, and through the links of the menu when it was closed. A filter opened its page at every arrow key
- After the end of a session, a click on **Delete** and a new sign-in opened an error page

## 2.6.9

**Check before upgrading.**
- `ibm_db`, the driver of the **AS/400 (DB2)** connections, is no longer installed by default: it takes half of the space of an installation, and works only with a DB2 Connect license. If you have connections of that type, copy `requirements-drivers.txt` as `requirements-override.txt` and take away the `#` in front of its line ([Database drivers](docs/configuration.md#database-drivers)). The **IBM i (AS/400)** connections do not use it.
- A query saved without its SQL, its connection or its URL found no errors and closed the open ones. Now its checks fail, and the alert says why: complete it, or turn it off.
- A webhook can receive two new events, `monitor_late` and `monitor_undelivered`. In the first one, which is about more than one query, `query.id` is `null`.

**Added**
- An alert when ErrorEngine is not checking a query that is due, whatever the reason, as with a full disk: an email to `ERRORENGINE_ADMIN_EMAILS`, a message to the channels of the query, a red bar on every page, and 503 from `/api/health`. A second message says when the checks come again
- An alert when an address or a channel stops getting the notifications, sent once to those that still do: until now only the pages said **Not delivered**
- HTTP sources: user name and password (Basic) among the kinds of authentication. They are no longer accepted inside the URL, where they were saved and shown unencrypted
- **Test query**, **Run now** and **Logs** say when rows with the same key fields count as one error

**Changed**
- Only a refusal uses up the attempts of `NOTIFY_ATTEMPTS`: an address that does not exist no longer takes away the notification of a channel that is down at that moment, and a mail server that asks to try later is waited for
- The whole answer of an HTTP source must arrive within `DB_QUERY_TIMEOUT_SECONDS`, and be at most 50 MB (`HTTP_MAX_MB`)
- Telegram, Teams and Slack show every column of an error, up to 300 characters, instead of the first two
- An email cuts the values longer than 2,000 characters, and attaches the CSV file that has them whole
- The form of a query does not save it without its SQL, its connection or its URL
- A regular expression of a routing rule has one second for each value. Some take years on a short text, and stopped the pages and the checks

**Fixed**
- A query could stop finding errors without a word. It happened after a text cut in the middle of an emoji, as some APIs give, and after the database of ErrorEngine had been busy for half a minute, as during a backup or an antivirus scan
- A server that sent its answer a little at a time, or a database that disappeared while it ran a query, held a check for good: four of them stopped all the others. A compressed answer of a few KB could fill the memory
- A text of more than 998 characters without a line break made the mail server refuse the whole email, with all its errors
- An API key pasted with a space in front, or a header that is not valid, appeared as it is in emails, webhooks, logs and pages. With `LOG_LEVEL=DEBUG` the log had the addresses of the channels
- With a reminder interval equal to the one of the checks, every other reminder was missing
- A webhook that takes the message and answers after more than 30 seconds got it again every hour, for as long as the error was open
- A query changed or deleted during its check left errors that belonged to no query, or notified the same ones twice
- After a clock ahead of time was put right, the checks and the retries waited until the time it had shown
- Anybody on the network could fill the disk with large requests, without signing in
- Two copies of ErrorEngine on one computer, on different ports, signed each other out
- A daily query that waited for a free thread until its time window ended was not checked that day
- `NaN` and a byte order mark in a JSON answer, or a text of SQLite that is not UTF-8, made the check fail. The accents of a JSON answer that does not declare its encoding could come out wrong
- `SELEC` was refused as a statement that changes data. Now the message asks if you meant `SELECT`
- With one email for each error, a stop halfway sent the first ones again

## 2.6.8

**Check before upgrading.** The database drivers have a file of their own, `requirements-drivers.txt`, and all of them are installed. If you had put a `#` before some of them in `requirements.txt`, copy the new file as `requirements-override.txt` and delete there the lines you do not need ([Database drivers](docs/configuration.md#database-drivers)). If you install the packages by hand, name both files: `pip install -r requirements.txt -r requirements-drivers.txt`. For IBM i nothing to do: a `JAVA_HOME` already set goes on working.

**Added**
- Docker: `docker compose run --rm errorengine --set-password`, then `docker compose up -d` ([Installation](docs/installation.md#docker)). The database, the log and the key stay in a volume; the settings go in `compose.override.yaml`, which an update does not touch
- `.\start.bat --backup`, or `bash start.sh --backup`, copies the database while ErrorEngine runs, and checks the copy. `--restore` puts it back, there or on another computer, and keeps the database it replaces ([Backup and restore](docs/installation.md#backup-and-restore))
- `--set-password` chooses a new password, and `--change-key` a new key for the saved passwords, without opening `.env`
- **Settings** shows which database drivers are ready and what the others need. The connection form offers all of them, and says it for the chosen type
- Python 3.15
- A guide to the [installation](docs/installation.md) on Windows, Linux and Docker: starting with the computer, HTTPS for the other computers, updating, backup

**Changed**
- IBM i: ErrorEngine finds Java by itself, where the installers put it, without `JAVA_HOME`, the `Path` or a restart. It passes over a Java older than 11, as the one of java.com, and the log says which one it uses; `ERRORENGINE_JAVA_HOME` in `.env` chooses another one. A JRE is enough. [Its guide](docs/ibmi-driver.md) is written again: install Java, download the driver, create the connection
- The connection form calls the library of IBM i **Library**, where it said Database
- Every package is pinned to a version, those that the packages need too: two installations are the same. `requirements.txt` changed, `ibm_db` is 3.4.0
- `start.bat` with an option ends without waiting for a key, and gives back the exit code
- After a change of `ERRORENGINE_ENCRYPTION_KEY` the log says at every start that the old key can be removed, as long as it is there
- git ignores every copy of `.env`, as `.env.bak`, where it ignored `.env` alone

**Fixed**
- A connection whose driver is not installed was shown in its form as the first type of the list, and a save changed it
- On Windows ErrorEngine did not find a Java that `java -version` found: the library it starts Java with does not look in the `Path`
- With the current Python, 3.15, the installation stopped at `ibm_db`, which had no version for it. On ARM, as a Raspberry Pi or Docker on a recent Mac, where it has none, it is left out

## 2.6.7

**Check before upgrading.** ErrorEngine now answers only the computer it runs on. If others reach it directly, as the browsers of the users, a reverse proxy on another machine or a monitor that reads `/api/health`, or it runs in a container, put `ERRORENGINE_HOST=0.0.0.0` in `.env` first ([From other computers](docs/installation.md#from-other-computers)). Nothing changes behind a proxy on the same machine that forwards to `127.0.0.1` or `localhost`. Scripts that read dates from the API find them all in one form, in UTC: `2026-11-13T17:00:00Z`.

**Added**
- The first start of a new installation writes `.env` by itself: the key that encrypts the saved passwords, the time zone of the computer and the password, which `start.bat` and `start.sh` ask for in the terminal. A `.env` with its key and its password stays as it is. Where the database is already there, a missing key still stops ErrorEngine: a new one could not read the passwords saved with the old one
- The README says how ErrorEngine works and what it is made of, and **Your first monitor** ends with an error that comes and goes

**Changed**
- ErrorEngine listens on this computer only, `127.0.0.1`, unless `ERRORENGINE_HOST` says otherwise, and at the start the log gives the address to open and who reaches it: the start scripts named port 5000 whatever the settings
- Every date of the API is in UTC, in the form of the webhooks, `2026-11-13T17:00:00Z`: some were in the form of the HTTP headers, others did not say their time zone, and the next check of `GET /api/scheduler/next` was in local time
- `start.bat` and `start.sh` prepare Python and run `serve.py`, which does the rest. They work from any folder, and stop with the reason when Python is older than 3.11 or a dependency is not installed, where they went on
- The log no longer has a `Task queue depth` warning at almost every page opened
- For contributors: `flask --app errorengine.app run --debug --no-reload` starts Flask's development server, and reads `.env`: `python -m errorengine.app` did not, and stopped for the encryption key it did not find
- For contributors: the code that nothing used any more is removed, `GET /api/stats` included, which no page and no document named; what was written in more than one place is written once, as the badges of a query and the fields of an error in the lists, the cleanup of each kind of record and the notices of the scripts. The CI also refuses tabs and blanks left at the end of a line

**Fixed**
- The query form said that changing the key fields closes the open errors and notifies them again: since 2.6.1 they stay open, and nothing is notified again
- The query form named the folder that the email templates had before 2.6.6
- In the query form, what is wrong with a field no longer goes away when another field of the same group is left, and screen readers read it with the field
- **Test the rules** with **Active errors** also said where the ignored errors go, for which nothing is sent
- A long name without blanks, or a long error, went past its box and the screen: on a phone, the state of a query and the button that closes a message were out of sight. Now it wraps
- The ZIP that GitHub makes had `start.bat` with the line ends of Linux, which the Windows shell can misread
- A query without a connection shows **No connection** in the lists, where it showed `N/D`; one thing is no longer written as many, as `1 queries` or `1 attempts`

## 2.6.6

**Check before upgrading.** The code moved into `errorengine/`: in the root stay what starts ErrorEngine (`serve.py`, `start.bat`, `start.sh`), the requirements, the tests and the documents. Update with git, or unpack the full zip into a new folder and copy `.env`, `instance/` (the database), `logs/` and `lib/jt400.jar` into it. The zip of the changes, unpacked over the old folder, works too but cannot remove the old files: they stay in the root, unused. After an update with git, the folders `channels/`, `db_drivers/` and `routes/` can stay with only `__pycache__` in them: delete them. Your own email templates move from `templates/email/` to `errorengine/pages/templates/email/`. The Windows service and the scheduled tasks start `serve.py` as before; Flask's development server is now `python -m errorengine.app`.

**Changed**
- The code is in `errorengine/`, grouped by role: `sources/` (where the rows come from, with the database drivers), `notifications/` (email, channels, routing rules and the pause) and `pages/` (routes, validators, templates and static files). The files keep their names
- The folders ErrorEngine uses are named once, in `errorengine/__init__.py`: the templates, the static files, the email templates, `lib/jt400.jar` and `instance/`, the folder of the database
- `CONTRIBUTING.md` is in `.github/`, with a line for each folder and module; `ROADMAP.md` is in `docs/`
- In the log, the name of each module starts with `errorengine.`, as `errorengine.monitor_service`

## 2.6.5

**Check before upgrading.** IBM i needs Java 11 or later, where Java 8 was enough: with Java 8 every check on IBM i fails with `Java version too old`, so install a newer Java and point `JAVA_HOME` to it ([IBM i driver](docs/ibmi-driver.md)). `requirements.txt` installs JPype 1.8.1 in place of 1.5.1, as `start.bat` and `start.sh` do at the next start; installed by hand, run `pip install -r requirements.txt`. On IBM i a column of binary data, as a CHAR FOR BIT DATA (CCSID 65535), now shows as `<binary>`, as with the other drivers: as a key field it makes the check fail, where its bytes read as text could make different rows one error, so turn it into text in the query.

**Changed**
- IBM i works on Python 3.14 too, with JPype 1.8.1
- `scripts/check_ibmi.py` is removed: what it tried on IBM i went as expected, and the connection form tests a connection

**Fixed**
- On IBM i the memory grew at every connection, until ErrorEngine restarted: each connection opens in a thread of its own, which stayed attached to Java after it ended. JPype 1.8.1 detaches it
- On IBM i the text of a CLOB, DBCLOB, NCLOB or XML is read: the value was the name of a JT400 object with its address in memory, as `com.ibm.as400.access.AS400JDBCClob@5dfcfece`, different at every check, so as a key field it notified the same error again at every check. A BLOB, a BINARY and a CHAR FOR BIT DATA are binary data, as with the other drivers, where they read as text in which different values could look the same

## 2.6.4

**Check before upgrading.** The pages now send a Content-Security-Policy that allows only the files of ErrorEngine: a reverse proxy that adds scripts or styles to the pages, or a stricter policy of its own, breaks them.

**Changed**
- The pages allow only the files of ErrorEngine, with a Content-Security-Policy (`default-src 'self'`, without `'unsafe-inline'`): a script or a style written in a page does not run, so HTML that found its way into a page could not run code in it. To get there, the script of each page is a file of its own in `static/js/pages`, loaded by that page only, and buttons and fields say what they do in `data-` attributes, which `static/js/app.js` runs; the styles are classes of `static/css/app.css`, and the colors of the types of channel come from their declarations, through `/channel-types.css`. The pages look and work as before
- For contributors: `tests/test_browser.py` opens every page in Chromium through Playwright, signed in and under the policy of the app, and fails on an error in the console, a breach of the policy, or a button or field that no longer does its work; the CI runs it in a job of its own, and checks the syntax of every file in `static/js`. Other tests fail on JavaScript or a `style` attribute in the HTML of the pages, and on a response without the policy

## 2.6.3

**Check before upgrading.** PostgreSQL connects through psycopg 3: `requirements.txt` installs `psycopg[binary]` in place of `psycopg2-binary`, as `start.bat` and `start.sh` do at the next start; installed by hand, run `pip install -r requirements.txt`. A PostgreSQL query runs as one statement: one with more than one now fails (`cannot insert multiple commands into a prepared statement`), where it gave the rows of the last; keep one statement per query. The values are those of psycopg2, for every type tried but a list of ranges, as `ARRAY[int4range(1, 3)]`, now written `[Range(1, 3, '[)')]` where it was `[NumericRange(1, 3, '[)')]`: if a query has one among its key fields, its open errors come back as new.

**Changed**
- On MySQL and MariaDB a connection without **Allow statements that change data** runs each query in a read-only transaction (`START TRANSACTION READ ONLY`): a function that writes, called from a SELECT, now fails with the reason MySQL gives, where it was rolled back, or saved on a table without transactions (MyISAM)
- `VALUES` and `TABLE`, where the database reads them, are read statements; `DECLARE` and the `SET` of the session count only on SQL Server, where queries start with them
- For contributors: each database driver declares its name, default port, the fields of its form, the package pip installs and how its database reads the text of a query (`db_drivers/reading.py`), and is registered with one line in `db_drivers/__init__.py`; the connection form reads the declarations, and a test compares the table of drivers in `docs/configuration.md` with them. CI also runs `tests/test_real_databases.py` on PostgreSQL 16, also through PgBouncer in transaction mode, MySQL 8.0 and 8.4 and MariaDB 10.11
- For contributors: each type of channel is one file in `channels/`, which declares what the pages show of it and the fields of its form, reads its form and sends: new errors, reminders, the messages of the service and the test go through the same send, and what each type sends stays the same. `CONTRIBUTING.md` says how to add a driver and a type of channel, and why the values a driver gives must not change
- For contributors: in the tests, the source, the mail server, the web services, the clock and the services of a check are stood in for through `tests/edges.py`, the only file that names where ErrorEngine reaches them. SMTP is a class, as Microsoft 365 is; a type of source offers the read of the rows of a query, and the test of a source is that read
- Python 3.14 is supported, but for IBM i: JPype 1.5.1, which it needs, has no build for it. The tests run on Python 3.11 to 3.14

**Fixed**
- The check of statements that change data read every database as standard SQL: on MySQL and MariaDB `SELECT 'x\'' , 1 INTO OUTFILE '/tmp/x' -- '` passed for a read, as did what follows `1--1` or hides in `"..."` text. It now reads each query as the database of its connection does: MySQL and MariaDB with `\'`, `#` comments, `--` only before a space, `"..."` as text and the code in `/*! */`, as the `sql_mode` of the session says (`ANSI_QUOTES`, `NO_BACKSLASH_ESCAPES`); Oracle with its `q'[...]'` text; PostgreSQL also where `standard_conforming_strings` is off; comments inside comments on PostgreSQL, SQL Server and Db2; SQL Server with `]]` in its `[...]` names and, as the `;` between statements can be left out, refusing `BEGIN`, `COMMIT`, `ROLLBACK`, `KILL`, `SHUTDOWN`, `BACKUP`, `DBCC` and the like wherever they are. A string, name or comment left open is refused, as the database could end it elsewhere, and so is a `--` comment broken by a carriage return alone: SQL Server ends the comment there, and ran what followed, `COMMIT` included
- On MySQL and MariaDB the check read the code in a `/*! */` or `/*M! */` comment as if the server always ran it, but the server runs it only where its version fits. `/*!99999 ' */ DROP TABLE t -- '` left an apostrophe the server skips, which opened a string that hid the `DROP` (the same with `CREATE` and `INTO OUTFILE`): the content of such a comment is now read on its own, and a string or name left open in it is refused, as is a comment inside it, which the server ends past the `*/` (`#` and `--` at the end of the line where the version fits, `/* */` past the first `*/` where it does not); the rest after the `*/`, which the server runs where the version does not fit, is read too
- A word that changes data, glued to a number with no space, was read as part of it and passed: `SELECT .1INTO OUTFILE '...'` (also `1e0INTO`, `1.5INTO`), `\N` (NULL) before `INTO` on MySQL and MariaDB, and `SELECT 1KILL 53` on SQL Server. A digit before a word now ends it, as the server reads two tokens (an unquoted name like `col1into` is refused as well, so quote it)
- The test of an AS/400 or IBM i connection gave the error as the driver wrote it: the secrets in it are now hidden, as for the other drivers
- `scripts/check_ibmi.py` sent its probes through the check of the text, which now lives in the driver and stopped the writing ones before they reached IBM i: it runs them past the check again, as it is meant to, so they reach JT400 and show what IBM i does with them
- PostgreSQL through PgBouncer in transaction mode refused the connection (`unsupported startup parameter in options: statement_timeout`): the time limit of a query is now set for its transaction, and nothing stays prepared on the server for the next client

## 2.6.2

**Check before upgrading.** Upgrade from 2.6.1 only: started on the database of a version before 2.6.0, ErrorEngine stops, says so in the log and leaves the database as it was. On 2.6.1, before upgrading, run once with **Run now** every query that has open errors, active or not, with its source answering: an open error that this check does not find, still open because of **Resolved after**, may keep the identity of before 2.6.1, and if it comes back it is notified again, so resolve it by hand if it should not be. A query saved before 2.6.1 with an interval that does not divide the day, as every 7 hours, now starts every day at its **First run at**, as the others do, and its times change: save it with an interval that divides the day. `MAIL_USE_TLS`, `NOTIFY_RETRY_HOURS` and `SECRET_KEY`, left in `.env` by older versions, are no longer named at startup: they were not read, and are not.

**Added**
- `scripts/check_ibmi.py` also tries, on your IBM i, what a connection without **Allow statements that change data** does with an INSERT, a SELECT that hides one and a CALL, and says whether each went as expected. It is safe: the table and the procedure it names do not exist, so nothing is written
- A line in the log when the days and the time window of a query leave it no time to run in the next 8 days

**Changed**
- On SQLite and IBM i a connection without **Allow statements that change data** is also read-only below the check of the text. SQLite refuses what changes data, temporary tables too, and attaches no other file: a function that writes, called from a SELECT, now fails with the reason SQLite gives, where it was rolled back. The IBM i driver (JT400) sends only the statements that start with SELECT, WITH or VALUES and refuses the others, CALL included (SQLSTATE 42505): on IBM i, which commits every statement, one that got past the check of the text was saved
- The check of statements that change data refuses a statement that starts with a name in quotes or brackets, as `[dbo].[CleanUp]`, which SQL Server runs as it runs `dbo.CleanUp`: it passed as a read. The message names it, as it names `dbo.CleanUp`
- On AS/400 and IBM i a `;` in the host, the database or the user is refused, in the test of a connection and at every check, also of a connection saved before: these fields go into the text of the connection, where on AS/400 `LIB;HOSTNAME=another` sent the saved user and password to another server
- A query never run, within its days and hours, shows **Now** as the **Next check** of the dashboard: the scheduler runs it at its next round, within a minute. It showed the next time of its interval, as 10:20 at 10:17
- In the list of channels the type of every channel has the same badge, in the color of the type, Webhook too

**Fixed**
- On PostgreSQL the query form read the text between `$$` as any database would: `SELECT $$delete$$` could not be saved, with an empty error, and with statements that change data allowed it asked to confirm a DELETE that is not there. The form now reads the query as the database of its connection does, as the test of the query did
- The query form showed no icon for Slack channels
- The query form said that channels receive the notifications "in addition to email", and the documentation that routing rules apply to email only: since 2.6.1 the rules choose channels too
- The help of the connection form for Oracle was in Italian
- A query form refused for its interval, as every 25 minutes, came back with the interval the query had before instead of the one typed

## 2.6.1

**Check before upgrading.** A program that reads the webhooks or the API gets numbers as numbers and dates in ISO 8601, where it got text; one that runs or tests a query through the API gets a job, whose result `/api/jobs/{id}` gives. A query without a time window and with **First run at** after midnight starts at that time every day, where it ran all day. With routing on, a channel receives only the errors of the rules that name it, or those that match no rule if it is a default channel: name your channels in the rules or among the default channels.

**Added**
- **Slack** channels, through an Incoming Webhook: new errors, reminders, the alerts of a query that cannot read its source and the test message. The values of the errors arrive as plain text, so a `*` or a `<...>` in them does not format, mention or link
- **Test the rules**, under the routing rules of a query: where an error goes, the rules it matches, its recipients and its channels, with values typed for the fields of the conditions or with the active errors. `POST /api/queries/{id}/routing/test` gives the same for each error, in `errors`

**Changed**
- Routing rules choose channels too, as they choose recipients: with routing on, a channel receives the errors of the rules that name it and, if it is among the new **Default channels**, those that match no rule, where it received every error. A rule can send to channels only. Under the rules, the form names the channels of the query that would receive no errors. Routing off, every channel receives every error, as before
- **Run now** and **Test** run in a pool of their own, 4 at a time: a slow query no longer keeps one of the threads of the web server, which with 4 such runs stopped answering. The page follows the run and shows the result as before; the API answers at once with a job, and `GET /api/jobs/{id}` gives the result, kept 10 minutes. While a run or a test goes on, another of the same query gets the same job
- Teams and Slack do not follow redirects, as webhooks and HTTP sources: a redirect could take the errors to an address that was never checked. The failed delivery says where it redirects, so that address can go in the channel
- Every database driver gives the values in the same form: numbers as numbers, one form whatever the column type (`12.000` and `12.0` are `12`, `1.500` is `1.5`; one that a float or JavaScript would change, as a long DECIMAL, as text), dates and times in ISO 8601 (`2026-11-27T10:00:00`, from JT400 too, which gave `2026-11-27 10:00:00.0`). Until now the drivers gave every value as text, JT400 apart: the same number had another identity in another column type or with another driver, and the webhook JSON had `"12"` from PostgreSQL and `12` from JT400. Webhooks, emails, CSV files, pages and API answers show the new forms; a routing rule that compares a decimal or a date as text may need the new one (`12` instead of `12.000`). The open errors saved before keep their identity: the first check finds them by the text they had, and nothing is notified again
- Saving other key fields keeps the open errors of the query: their identity follows the new key fields, from their saved data, and nothing is notified again; errors that become one are merged into the oldest, and the page says how many. Until now every open error was resolved and its row notified again as new. An error whose row lacks a new key field, as when the SQL changes too, is left to the next check
- **First run at** is the first check of every day, from the opening of the time window or from midnight, and nothing runs before it. A weekday window 08:00-18:00 every hour with First run at 09:00 started at 09:00 on Monday, after a day off, and at 08:00 on the other days: now at 09:00 every day. Without a window, every hour with First run at 09:00 ran all day, First run at setting only the minutes: now from 09:00 to 23:00. One before the start of the window, as 00:00 with a window from 08:00, sets only the minutes, as before. One after the end of the window is refused, as the query would never run; a query saved like that runs in its window, at the minutes of First run at, until its form is saved again
- The interval of a query divides the day (5, 10, 15, 20, 30 or 45 minutes, 1, 2, 3, 4, 6, 8, 12 or 24 hours...), so that every day has the same times: every 7 hours gave 00, 07, 14, 21 and then 3 hours to midnight. A query saved with another interval keeps its times until its form is saved again: First run at does not cut its day

**Fixed**
- After a day off a query waited for its First run at: with one after the end of a weekday window, as 20:00 with a window 08:00-18:00, it skipped the whole Monday at any interval (every 15 minutes: 164 checks a week instead of 205). Now Monday is like the other weekdays
- PostgreSQL binary values (bytea) were the text of a memory address, another one at every read: as a key field every check found new errors and resolved the old ones. Now `<binary>`, as from the other drivers, and a key field with binary data makes the check fail, saying which: binary values are not read, so they cannot tell errors apart. Turn it into text in the query, as hexadecimal

## 2.6.0

**Added**
- `MAX_ROWS`, 10,000 by default: a query, or an HTTP source, that returns more rows fails as a source that cannot be read, and creates or resolves no error; the log of the check and the alert after `MONITOR_FAILURE_THRESHOLD` failures give the reason. Until now every row was read, saved as an error and put in the emails: a JOIN gone wrong filled the memory, the database and the mailboxes. A query that really returns more rows needs `MAX_ROWS` raised, or `0` for no limit
- `EMAIL_MAX_ROWS`, 100 by default: a notification email lists at most that many errors, the first ones, and says how many more there are; the subject, the count and the email log keep the total, and custom templates get `errors_not_listed`. Until now every error went in the email: 2,000 errors made an email of 0.8 MB, which mail servers may refuse and mail programs cut. `0` lists them all, as before
- **Resolved after**, in the query: how many checks in a row without an error before it is resolved. 1, the default, resolves it at the first one, as before; with more, a row that comes and goes stays the same error instead of being resolved and notified again as new at every return
- **Pause notifications**, on the Dashboard and in the API, also with the token, for planned work: up to 3 days. The checks go on and nothing is sent, neither the notifications of the errors found, which show **Not sent: notifications paused**, nor the reminders, nor the alerts about the sources; a bar on every page says until when, with **Resume now**. At the end the errors still open go out, within a minute: not those notified before the pause, nor those resolved during it. A source that still fails after the pause gets its alert at the next failure; one alerted as failing that works again during the pause gets its recovery alert at the first check after it. `/api/health`, with login or token, gives `notifications_paused_until`
- Error states, on the errors list and on the page of a query, and through the API (`POST /api/errors/{id}/state`): **Assign** records who is on an error; **Ignore** takes it out of the list and of the counts, with nothing sent for it, into a view of its own where **Stop ignoring** brings it back. Both stop the reminders and last as long as the error: one that resolves and comes back is a new error, and is notified
- Past `EMAIL_MAX_ROWS` the notification email attaches all the errors in a CSV file named after the query, in UTF-8 as Excel reads it, up to 2 MB; beyond, the email says that the dashboard shows them all. `CSV_SEPARATOR`, `,` by default, `;` for Excel where the comma is the decimal separator, with the decimal numbers written with the comma. A text that starts with `=`, `+`, `-` or `@` gets a `'` in front, so that spreadsheet programs do not run it as a formula. Custom templates get `attachment`, the name of the file
- The errors list and the run log in pages of 50, the filters kept from one page to the next. With 2,000 active errors the errors page weighed 5.2 MB and took 1.3 s to open, now 160 KB and 0.08 s; the run log showed only the latest 100 runs, now all those kept

**Changed**
- The plain-text part of the notification emails lists the errors of the HTML, one line each: until now it had only their number. Microsoft 365 sends the HTML only, as before
- Every page fits the width of a phone: at 390 px, 12 of the 15 pages were wider than the screen, by up to 611 px. The tables scroll inside their box; the forms and the pages of a query and of the statistics are one column; filters and buttons wrap; the chart of the statistics shows as many dates as fit
- On the errors list and on the page of a query, the actions of an error are **Resolve** and, under it, **Assign** and **Ignore**
- `GET /api/errors` leaves out the ignored errors, as the list does: `?state=ignored` lists them, `?state=assigned` the assigned ones, and each error has `state` and `assigned_to`. The API token can also set the state of an error and pause the notifications
- The identity of an error, the hash of its key values, is computed in a new way: a value with `|` in it no longer merges two errors, as `a|b` and `c` did with `a` and `b|c`, and NULL is no longer the same as an empty value. At the first start the open errors get the new identity from their saved row, so nothing is notified again; an error the old identity hid inside another appears at the next check, and is notified
- A query that returns two columns with the same name fails, saying which: until now the rows kept only the value of the last one, and a key field could take the wrong one. Give each column its own name with `AS`
- Numbered migrations of the database, for the changes that new columns and indexes cannot make: each runs once at the first start, in order and in one transaction, and the log names it. One that fails leaves the database as it was and ErrorEngine does not start, so make a backup before upgrading
- The **Statistics** page with months of errors: the average time to resolve and the errors of each day are counted by the database instead of reading every error, with the same numbers. With 210,000 errors the numbers of 30 days went from 1.4 to 0.2 seconds and the chart from 0.3 to 0.05
- Indexes on the internal database for the reads ErrorEngine makes most often: the active errors of each check and of the scheduler, which looks for deliveries to retry every minute, the latest runs of a query, the cleanup, the dashboard and the logs. With some months of data (210,000 errors, 300,000 runs) the scheduler's read went from 28 ms to 1 ms and the dashboard from 83 to 31 ms. An existing database gets them at the first start, in about a second for 80 MB, and the log names them
- An active error shows its row as the latest check returned it, in the pages, the reminders and the retries: until now it kept the values of the first check, so a status that changed in the source did not show. The key fields, which make it the same error, do not change
- A query that cannot read its source is tried again at the next round, then after 1, 2, 4, 8 minutes and so on, never less often than its interval and at least once an hour. Until now it was tried every minute, whatever its interval: a few sources that did not answer, each holding a thread up to its timeout, kept the threads busy and delayed every other query. The alert after `MONITOR_FAILURE_THRESHOLD` failures comes as before, about 2 minutes after the first one; **Run now**, or saving the query from its form, does not wait
- On PostgreSQL a connection without **Allow statements that change data** runs each query in a read-only transaction (`BEGIN READ ONLY`, which also works through PgBouncer): a function that writes, called from a SELECT, now fails with the reason the database gives, such as `cannot execute DELETE in a read-only transaction`, where until now it was rolled back without a word. A COMMIT in the query ends that transaction: against someone set on writing, the protection stays a database user that can only read

**Fixed**
- The same error could be active twice, when two checks of a query ran at the same time after a long delivery outlived the lock, and the copy then stayed active for ever. At the first start the copies are resolved, the first one stays; the database now refuses another copy, and the check that meets one stops and says so
- HTTP sources, webhooks and Teams no longer call link-local addresses and the other metadata services of cloud servers (169.254.169.254, `100.100.100.200`, `fd00:ec2::254`), nor the names that lead there: an HTTP source pointed at the metadata service of the machine showed its credentials in the test of the query. The check of the query fails, and the channel gives up at once, with the reason. `localhost` and the private networks stay allowed
- The forms of connections, queries and channels refuse a password, token or header value typed as ErrorEngine saves it, encrypted, as in a backup or in the database: it was saved as it was, then decrypted and sent to the server of the form, so whoever had a copy of the database and could edit a connection could send its password to a server of theirs
- A mail server, or a channel, that did not answer for more than about 80 minutes used up the 5 attempts of a notification: the error showed **Not delivered**, and nothing went out when the server answered again, not even the reminders. Now a service that does not answer (a connection that fails, a timeout, a 5xx), or email settings that do not work, such as a wrong password, do not use up the attempts: the notification waits, one attempt an hour, and goes out when it can. A refusal, such as an address the mail server does not know or a 4xx of a channel, still ends with **Not delivered**; `NOTIFY_ATTEMPTS=1` still means no retries
- The night the clock goes back, a query checked every hour or more often no longer stops: one every 15 minutes went 75 minutes without running, one every hour 2 hours, as the hour that comes twice was taken for one already checked. It now keeps its rhythm through that hour, and a source that keeps failing is no longer kept waiting an hour more in it. Longer intervals keep their times of day, as before: a daily query at 08:00 runs at 08:00, one at 02:30 runs once the night that hour comes twice, and the night it does not exist at 03:30, 24 hours after the day before, instead of at 03:00. The **Next check** of the dashboard is the check that runs: in the hour that comes twice, and after the last check of a day that the interval does not divide (every 7 hours, 00:00 and not 04:00), it showed another one
- The check of the statements that change data reads the `$$` and `E'...'` text of PostgreSQL: `SELECT $$'$$; DELETE FROM t; COMMIT; --'` and `SELECT E'\''; COMMIT; DELETE FROM t; --'` passed for a read, and deleted the rows on a connection that does not allow it. A query that uses them for text, as `SELECT $$DELETE$$ AS label`, is no longer refused

## 2.5.1

**Added**
- `/api/health` says `busy` when a query has waited more than a minute for a free thread: still 200, as ErrorEngine works, late. With login or token it also gives the queries running and waiting, and the log says once which queries hold the threads
- A warning at startup when ErrorEngine listens beyond this computer without `ERRORENGINE_HTTPS`: the password would cross the network unencrypted

**Changed**
- A number in `.env` out of its range stops ErrorEngine at startup, and the log gives the range: a wait of `0` seconds made every call fail, a session of `0` hours ended at once
- `/api/stats/...?days=` goes from 1 to 365: 700,000 days held the server 4.8 s and 650 MB of memory
- The connection form does not show the port for IBM i (AS/400), which does not use it

**Fixed**
- Connections that allow statements that change data: what the query changes is saved, at every check and when it is tested, and the confirmation before the test says so. Until now the statement ran and what it changed was undone when the connection closed, except on IBM i, which saved it, and for a table created or dropped on SQLite, MySQL and Oracle, which stayed; on PostgreSQL, SQL Server and Oracle a statement without rows, such as an INSERT, ended with an error
- The query form checks on the server too what the page checks: the times (`8.30` dropped the start of the window without a word) and the choices of its lists. The addresses of the recipients are checked on the server, and on the page, where the check never ran: `a@b.it; c@d,it` was saved as two wrong addresses. The server takes the addresses the page takes: one with an apostrophe is no longer refused by the routing rules
- The routing rules API refuses `"false"` as text for `stop_on_match`, `is_active` and `case_sensitive`, which was read as true; the test email refuses an address that is not one
- Test connection in the edit form, with the password left empty: it tests the fields as typed, with the saved password if the server is the same. Until now it tested the saved connection, and could say the connection worked for a host just changed
- API: a failure is JSON too, a 404 was an HTML page
- HTTP sources: the columns are the fields of every row, not only of the first. An answer that is a single object is a failure of the source, not an error that never resolves
- A check whose lock cannot be taken, with ErrorEngine's database busy, is skipped: it no longer counts as a failure of the source, nor frees a lock that may be another's
- Teams cards show the values of the source as text: `[text](address)` in a row is no longer a link
- The check of statements that change data also reads a statement that starts with a sign: `{CALL LIB.PROC()}`, and a `DROP` after a MySQL comment line starting with `#`, passed as reads
- The check of statements that change data reads as code what MySQL runs inside comments such as `/*!50000 DROP TABLE orders */` (MariaDB `/*M! */` too), which passed as a read. `DECLARE` and `SET DATEFORMAT`, which SQL Server queries often start with, no longer count as statements that change data
- An email address with letters outside ASCII (`andrea.bianchì@...`) is refused, by the page too: smtplib could not send that email, to any of its recipients

## 2.5.0

**Added**
- `ERRORENGINE_HTTPS`: behind a reverse proxy with HTTPS, the session cookie travels only over HTTPS, and the sign-in page says so when it is opened with `http://`. HSTS is up to the proxy: it covers every port of the host name
- `ERRORENGINE_TRUSTED_PROXY`: the address of the reverse proxy. From it, the client address (in the log and for the limit on wrong passwords), the host and `https` come from its `X-Forwarded-*` headers; from anyone else the same headers are dropped
- Connections: **Allow statements that change data**, off for a new connection. Without it, a query with INSERT, UPDATE, DELETE, a procedure (EXEC, CALL) and the like is refused when saved, tested or run, **Run now** included; with it, each save asks to confirm, on the server. The check reads the text of the query: it stops mistakes, not someone set on getting around it, and the guarantee is still a database user that can only read. On upgrade, a connection allows them if one of its queries already uses them, and the log says which
- Passwords and tokens saved in the database are encrypted with `ERRORENGINE_ENCRYPTION_KEY`, now required, kept in `.env` with the other secrets of the instance: the passwords of the connections and every text of the settings of HTTP sources and channels, except what their forms show (address, method, type of authentication, names). Without the key ErrorEngine does not start, and the log gives the command that generates it. At the first start those saved in clear are encrypted and the database file is rebuilt without them: make a backup before, which holds them in clear. With the wrong key ErrorEngine starts, and the log names what it cannot read. Several keys separated by commas change the key: the first encrypts, all of them read
- `DATABASE_URL`, already read, is documented: the database can be a SQLite file in another folder or on another disk of the same machine, apart from the instance
- HTTP sources: the API key can go in the query string (**API key in**), sent as a parameter of the request and saved encrypted, not written in the URL

**Changed**
- The forms no longer show the saved passwords, tokens, channel addresses and header values: left empty they stay, for the same server only, `(saved)` keeps a header, and Authentication **None** removes the token of an HTTP source. A form that comes back with a problem asks to type them again
- HTTP sources and webhooks no longer follow redirects, which would take the saved token and headers to another server: a redirect is an error that names the address to put in the URL
- The API token can read, and send only the requests of the API reference that change something: run or test a query, test its routing, a connection or a channel, resolve an error. Enabling a query, routing rules, SQL or a server typed in a form, test emails and the cleanup need a signed-in session: the token gets 403, and the log says so
- On Linux and macOS the files ErrorEngine creates, database and logs included, can be read only by the account that runs it; the log names `.env` and the database files when other users can read them
- `ERRORENGINE_API_TOKEN`, when it is set, needs at least 32 characters: a shorter one is refused, and the log says so at startup. The command in the docs generates 64
- Deprecated SQLAlchemy calls replaced; the tests now fail on any warning, those of Python 3.13 about connections left open included
- The check for statements that change data reads the whole query, no longer its first word only: `WITH ... DELETE`, `SELECT ... INTO` and a second statement after `;` count too, `SET NOCOUNT` and `SET TRANSACTION ISOLATION LEVEL` before a SELECT do not
- **Sign out** ends the session in every browser, copies of the cookie included, and a restart of ErrorEngine ends the open sessions: after one, sign in again
- `SECRET_KEY` is no longer used: the key that signs the session cookie is new at every start, as a restart ends the sessions anyway. If it is still in `.env`, the log says so at startup
- Unused code removed: styles no page used, the global names of the page scripts, `black` and `isort` from the development requirements
- Code comments trimmed to the reasons behind the code; tests that repeated the same cases merged, one helper for the queries the tests create

**Fixed**
- Cross-site request forgery (CSRF): a page of the same host on another port, or of another host of the same domain, could make a signed-in browser change or delete queries, connections, channels and logs. The forms and the requests of the pages that change something now carry a token of the session, checked by the server; a request the browser marks as coming from another site is refused even with it. Scripts with the API token do not need it
- Clickjacking: another site could show ErrorEngine in a frame and lead the user to click its buttons. The responses now forbid frames, tell the browser not to guess the type of a file and do not give the page address to other sites. `.js` and `.css` keep their type even where the Windows registry says `text/plain`
- The responses no longer name the web server (`Server: waitress`)
- After a wrong password, the request waited a second holding one of the threads of the server, and the attempts had no limit. Now, after 5 wrong passwords in a row from the same address, even sent together, that address waits a minute before the next try, and no thread waits. Behind a reverse proxy, set `ERRORENGINE_TRUSTED_PROXY`: otherwise every attempt seems to come from the proxy, and the wait applies to everyone
- A user name with a line break, typed at sign-in, could add a line of its own to the log
- The error of a channel that does not answer, or redirects, no longer shows its address: only the parts that looked like a token were hidden, so an address such as Zapier's or Home Assistant's stayed readable in the database, on the pages and in the log. The address, token and headers of the channel are now hidden exactly, in the messages saved before too, at the first start
- A query, connection or channel form that cannot be saved comes back as it was sent, passwords, tokens and webhook addresses excepted, and says what to fix. Until now the server saved key fields made of commas only, an interval of 0 or below, days that are not 1 to 7, a channel without its address, and answered with an error page to a connection or channel without a name, a port that is not a number, headers that are not a JSON object or a channel type it does not know
- Routing rules through the API: an operator sent as a list or a regular expression sent as a number no longer give an error page; a number is kept as text, as the page sends it
- A query name already in use is said so, instead of an error with the details in the log
- Days saved as something other than numbers no longer break the dashboard, the list of queries and the form
- A page left open kept the session alive for ever: what it asks by itself every 30 seconds, and its own reloads, counted as activity. Now only what the user does counts, opening a page or changing something, for the hours of `ERRORENGINE_SESSION_HOURS`

## 2.4.2

**Added**
- Statistics of one query: chosen in the menu at the top or with a click on its row in **Details by query**, the cards and **Errors over time** show only that query, while **Top queries** and the table keep all of them; **Full statistics** on the query page opens on that query. `/api/stats/overview` and `/api/stats/timeline` take `query_id`
- In the API reference: `POST /api/queries/{id}/test`, which reads the source of a query without recording errors, and `POST /api/queries/{id}/routing/test`, the recipients the routing rules choose for the active errors or for the ones sent

**Changed**
- `MAIL_USE_TLS` is no longer read: `MAIL_SECURITY` replaced it in 2.3.0. With `MAIL_USE_TLS=false` and no `MAIL_PORT` or a port other than 465, or `true` with port 465, email now goes out with the other encryption: the warning at startup says so and names the `MAIL_SECURITY` that keeps it as it was. `NOTIFY_RETRY_HOURS` gets a warning too
- API: `/api/tags` and `/api/routing/operators` removed, no page called them. The tags of the queries and the operators of the routing rules work as before
- Unused code removed: two date functions of the page scripts, a fallback for Python versions older than the supported ones
- Tests that repeated the same setup merged, duplicates removed

**Fixed**
- A second copy of ErrorEngine started on the same port unlocked the queries the first one was running and started a second scheduler. Now it takes the port before anything else: it stops at once, and the log asks whether ErrorEngine is already running
- SIGTERM (`kill`, `systemctl stop`, `docker stop`) ended ErrorEngine on the spot: now it stops as with Ctrl+C, after the queries still running
- A setting that takes a number but held something else stopped ErrorEngine with a Python traceback, `ERRORENGINE_THREADS` and `ERRORENGINE_PORT` only after the scheduler had started: now it stops before starting anything, with a line that names the setting
- `POST /api/queries/{id}/routing/test` failed without a body, or with errors in another shape: now without a body it uses the active errors, and another shape gets the one expected

## 2.4.1

**Added**
- `ERRORENGINE_THREADS` in `.env`: the requests the web server handles at the same time (4, as before)

**Changed**
- AS/400 (DB2): the default port is 446, the DRDA port of IBM i, instead of 50000, the one of DB2 on Linux and Windows
- The docs say what `NOTIFY_ATTEMPTS` above 5 does: the further attempts come every 60 minutes
- Unused code removed: a dashboard script that no page loaded, two Python functions nothing called

**Fixed**
- A connection saved without a port did not connect with Oracle and AS/400 (DB2): it now uses the driver's default, as the test in the form already did, and the form shows the AS/400 one
- A routing condition with quotes in its value was cut short when the rule was opened and saved again
- An inline email template that starts and ends with Jinja code (e.g. `{% if errors %}…{% endif %}`) was taken for a template name and replaced by the default one
- Emails sent through SMTP had no `Date` and `Message-ID` headers: some mail servers do not add them, and spam filters count it against the sender
- Errors while saving or deleting a query showed the database error on screen, SQL and values included: now the details go only in the log
- A `TIMEZONE` that does not exist became UTC without a word: now the log says so at startup
- Resolving an error already resolved moved its resolution time
- An HTTP source that returns plain values instead of objects failed with a Python error: now it says what it found
- The API took routing rules with an operator that does not exist, whose condition never matched, and failed on rules sent in the wrong shape

## 2.4.0

**Added**
- **Send sample email** in the query form: the email as the form is now, saved or not, with the rows of **Test query** or the latest errors of the query, to the addresses typed. A template that cannot be used is reported there
- Webhooks: the `errors_reminder` event for reminders and `error_ids`, the id of each error: the same in reminders and retries, and the one `POST /api/errors/{id}/resolve` takes. Telegram and Teams tell reminders from new errors
- Query form: **Emails** for routing (one per recipient, or one per error), the API key header and the headers of HTTP sources
- Errors whose notification was given up show to whom and why, on the errors page and on the query page; a filter on the errors page lists them, and the dashboard counts them

**Changed**
- Failed notifications: 5 attempts, the first and then after 1, 5, 15 and 60 minutes, sent by the scheduler also between the checks of the query and outside its time window. `NOTIFY_ATTEMPTS` replaces `NOTIFY_RETRY_HOURS`, which kept trying for 24 hours (about 30 attempts): if it is still in `.env`, a warning at startup says so
- An email subject with something between braces that is not a placeholder (e.g. `{query}`) goes out with it as written, and saving the query points it out
- One SMTP connection for all the emails of a check
- The log has one line per delivery attempt, whatever the number of errors: what went out, what is still pending and when it is tried again, what was given up, and why
- A disabled database connection stops its queries: they are skipped, not failing, and the lists say "Connection disabled"
- Opening the query form no longer runs the query: the fields offered by routing come from the latest errors, or from **Test query**
- Webhook `timestamp` in UTC with a `Z`, to the second (`2026-11-13T17:00:00Z`)
- Telegram and Teams: "New errors" or "Errors still active", and "Time" for the time of the message
- The query form says when email is off

**Fixed**
- Failed notifications were sent again only at the next check of the query, not after 1 to 60 minutes as the docs said: a query checked once a day tried again the next day, and gave up if that attempt failed too
- An address the mail server refused, while it took the others, counted as reached: now it gets the attempts of a failed notification, and the error shows the server's reason. With Microsoft 365 a refusal comes back later as an email to the sender, which ErrorEngine does not see
- An unknown placeholder in the email subject blocked every email of the query
- Saving a query dropped what the form did not show: a disabled connection or channel, the routing aggregation, the HTTP headers and the API key header name
- An HTTP query that had been a database query kept reading the database
- Key fields missing from the results merged every row into a single error: now the check fails and names the missing fields; the same with no key fields at all (e.g. `,`)
- A query left locked by a check cut short (ErrorEngine stopped while it ran) was skipped for about 15 minutes after a restart: now it is unlocked at startup
- The email log showed the subject of failed emails with its placeholders
- Texts that said something else: routing with no rules (errors go to the default recipients, or to nobody), Resolve (a row the query still returns comes back as a new error and is notified again), Run now (it said "Done" also when the notifications had not gone out), reminders (they go out at the checks of the query), automatic cleanup (server time), sign-in without `SECRET_KEY` (ErrorEngine does not start), export of the errors (only the active ones)

## 2.3.0

**Added**
- Microsoft 365 through Microsoft Graph: an application registered in Entra ID sends the emails, with no mailbox password and no SMTP AUTH (Microsoft turns SMTP with a password off by default at the end of December 2026)
- SMTP relay without login: leave `MAIL_USERNAME` empty; `MAIL_SECURITY=none` for an internal relay without encryption (never with a password)
- Email can be turned off: with `MAIL_SERVER` empty, notifications go only to the channels
- Settings show how emails go out: method, server, sign-in and sender

**Changed**
- `MAIL_SERVER` no longer defaults to `smtp.office365.com`: a `.env` without it now has email off, as Settings and the startup log say
- `MAIL_SECURITY` (`starttls`, `ssl`, `none`) replaces `MAIL_USE_TLS`, which is still read; without `MAIL_PORT` the port follows it (587, 465, 25); `MAIL_DEFAULT_SENDER` defaults to `MAIL_USERNAME`
- `.env.example` keeps only the settings most installations need; the full list is in `docs/configuration.md`
- Code comments trimmed to the reasons behind the code; tests grouped by feature, duplicates removed
- Unused validation functions removed (no form called them)

**Fixed**
- SMTP connections left open when the sign-in or STARTTLS failed

## 2.2.0

**Added**
- Login (single user) and API token for scripts
- Production server (`serve.py`, Waitress) with rotating log file
- Recipients of each notification shown in the error list
- Settings show the server log: where it is, how much space it takes and how it rotates
- Pages refresh when errors change; query filter on the Errors page
- New database columns added automatically at startup
- Failed notifications retried until every recipient and channel gets them, with waits from 1 minute up to 1 hour; after `NOTIFY_RETRY_HOURS` (24 by default) the error shows "Not delivered". A channel that refuses for good (HTTP 4xx other than 408 and 429) is not retried
- Alert when a query keeps failing, and when it recovers
- Connection and query timeouts for every driver, SMTP and HTTP timeouts
- Queries run in parallel: a slow source no longer blocks the others
- Health check with scheduler status; failing queries and the version only with login or API token
- Time windows past midnight (e.g. 22:00–06:00); a warning when a query is saved with no day selected (it runs every day)
- CI on GitHub: tests on Python 3.11, 3.12 and 3.13, flake8 and a dependency audit on every push

**Security**
- Email templates rendered in a sandbox: no access to Python objects, configuration or files
- Scheduler REST API (Flask-APScheduler) turned off
- `start.bat` and `start.sh` run `serve.py`, also on Linux (gunicorn removed: each worker would start its own scheduler); `python app.py` is for development only and listens on 127.0.0.1
- Names and server messages can no longer run code in delete confirmations and channel tests
- SMTP server certificate and name checked (they were not); `MAIL_CA_FILE` for an internal CA
- Test query: statements that change data (DELETE, DROP...) show the same warning as saving, and the server runs them only once confirmed
- Tokens and keys in URLs hidden from error messages, logs and alerts (e.g. `apikey=`, Telegram bot token)
- Dependencies updated: the old pinned versions had 43 known vulnerabilities (Werkzeug, urllib3, requests, Flask, python-dotenv)

**Changed**
- Everything in English: interface, emails, notifications, messages, logs, code comments and tests
- Python 3.11 to 3.13 supported (3.10 has reached end of life)
- Test and development tools moved to `requirements-dev.txt`
- Fonts and icons served by the app: the interface works without Internet access
- New logo, an engine warning light, also used as favicon
- Dashboard: problems first (failing queries, then the ones with most errors); failed emails shown under "Emails sent today"
- Clearer actions: on/off switch in the lists, Activate/Deactivate button with a label in the query detail
- Statistics, "Errors today" and "Emails sent today" follow the configured time zone; the chart includes today
- README and docs rewritten: sign-in setup, every setting, production server, backup; new screenshots
- Teams channels through Workflows: guide in the channel list and in the docs (Office 365 connectors stopped working in May 2026)
- Unused code and imports removed

**Fixed**
- AS/400 (ibm_db): every query failed when closing the connection
- IBM i: DECIMAL values converted to numbers, also integers beyond 19 digits (they came out wrong); queries starting together no longer fail while starting Java
- Time windows: the last slot of the window was skipped
- HTTP sources: the API key typed in the form was never sent; a response without the JSON path became an error (and resolved the real ones), now the source is reported as failing
- Case-insensitive regex conditions changed meaning (`\D` became `\d`); an invalid regex is refused when the rule is saved
- Deleting a query with email history failed on databases that enforce foreign keys
- Channels: a Teams Workflows answer (202) counted as a failure; Telegram messages with `<` or `&` and webhooks with decimal values not sent
- Internal database locked while notifications were sent (SQLite now in WAL mode)
- Query detail showed "API" as source type for database queries
- Saving a query with an empty field stored the text "None": an empty email template became an email with "None" as body
- Query detail: active errors counted only up to 50, tag links broken by a space after the comma, an empty tag badge
- Tag filter: "prod" also showed "preprod"
- Write-query warning: "I know what I'm doing" did not save, a second click was needed
- Editing a routing rule turned it back on; the form allowed priorities up to 100, the server up to 1000
- Settings showed a hard-coded version and database
- Layout: card titles pushed to the right, "Actions" headers not aligned, a tick inside switches, grey warning buttons
- `LOG_LEVEL` in `.env` was ignored

## 2.1.2

- Fix `validate_key_fields` return value, `is_not_empty` operator, `api_query_status` 404
- Test suite expanded from 85 to 153 tests
- Old `routes.py` removed

## 2.1.1

- IBM i (AS/400) driver via JT400 JDBC
- Schedules anchored to a reference time instead of the last run
- Fix `MonitoredQuery.__repr__` indentation (was unreachable)
- Add missing `__repr__` to `DatabaseConnection`
- Replace deprecated `datetime.utcnow()` with centralized `get_utc_now()`
- Split `routes.py` into `routes/web.py` and `routes/api.py`
- Fix missing `logger` import in API routes
- Remove unused imports

## 2.1

Multi-database, HTTP sources, notification channels, tags, statistics page.

## 2.0

Conditional routing, reminders, time windows, cleanup automation.

## 1.0

Initial release.

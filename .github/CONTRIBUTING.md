# Contributing

To report a vulnerability, do not open an issue: see [SECURITY.md](SECURITY.md).

## Setting up

```bash
git clone https://github.com/mpescimoro/ErrorEngine.git
cd ErrorEngine
python3 -m venv venv
venv/bin/pip install -r requirements-dev.txt
venv/bin/python -m pytest
```

On Windows create the environment with `py -3 -m venv venv`, then use `venv\Scripts\pip` and `venv\Scripts\python`.

The tests need no database and no network. Those that open the pages need a browser, see [JavaScript and styles](#javascript-and-styles). CI runs them on every supported Python, together with the checks in `.github/workflows/ci.yml`. Before a pull request, also run:

```bash
venv/bin/flake8 --select=E9,F,W1,W2,W3,W6 --exclude=venv,.venv,static .
```

`flask --app errorengine.app run --debug --no-reload` starts the development server of Flask, only for this computer. It reads the same `.env` as `serve.py`, which creates it at its first start. Without `--no-reload` there would be two processes, each with its own scheduler.

## Where the code is

The root has only what installs and starts ErrorEngine:

- `serve.py`: the server and its commands. `start.bat` and `start.sh` prepare Python and run it
- `requirements.txt` and `requirements-drivers.txt`: the packages
- `Dockerfile` and `compose.yaml`

The code is in `errorengine/`, and its `__init__.py` names the folders that the program uses:

- `app.py`: creates the app, with its settings, the headers of every response and the scheduler
- `config.py`: the settings, read from `.env`
- `first_start.py`: the settings that a new installation writes in `.env`, and the commands for a new password and a new key
- `backup.py`: copies the internal database and puts it back
- `version.py`: the version
- `models.py`: the tables of the internal database. `migrations.py` adds to an existing one the tables, the columns and the indexes that it lacks
- `auth.py`: the sign-in, the API token and the check of the CSRF token
- `encryption.py`: encrypts the saved passwords and tokens. `form_secrets.py` keeps them out of the forms
- `monitor_service.py`: runs a query, turns its rows into errors and notifies them
- `scheduler.py`: finds the queries to run, every minute. `jobs.py` runs in the background what a page or a script asks for
- `cleanup_service.py`: deletes old logs and resolved errors
- `utils.py`: the time zone, the secrets to hide in messages, and small helpers
- `sources/`: where the rows come from. `data_sources.py` reads a database connection or an HTTP address. `db_drivers/` has a driver for each database, `reading.py`, which knows how each one reads the text of a query, and `jvm.py`, the Java of IBM i
- `notifications/`: where the errors go. `notification_service.py` and `channels/` send them to the channels, `email_service.py` by email. `routing_service.py` applies the routing rules, whose regular expressions run in the process of `regex_process.py`. `notification_pause.py` is the pause
- `pages/`: the pages and the API. `routes/web.py` has the pages and `routes/api.py` the API. `validators.py` checks the email addresses and the routing rules. `templates/` has the HTML, with the emails in `templates/email/`, and `static/` the scripts, the styles and the images

The rest is `docs/`, `tests/`, where `edges.py` names the modules that the tests replace, and `lib/`, for `jt400.jar`. ErrorEngine creates `.env`, `instance/` with the internal database, and `logs/`: git ignores them.

## Adding a database driver

1. Write `errorengine/sources/db_drivers/<name>.py` with a subclass of `DatabaseDriver`, from `base.py` in the same folder. Declare what differs from the defaults:
   - `label`, the name that the connection form and the guides show, and `default_port`;
   - `network`, `port_field`, `credentials`, `database_label` and `database_help`, the fields of the form;
   - `library`, the module it connects with, imported only in `connect()` so that the driver is known even when the module is missing;
   - `package`, what pip installs, with the name it has in `requirements-drivers.txt`. If the driver needs more than that, declare `needs()` and `guide`, the page that says what to do;
   - `semicolon_free`, the fields that the driver joins into the text of the connection;
   - `reading`, how the database reads the text of a query: where strings, names and comments begin and end, and the words that its read statements start with. Every driver declares it, and a test fails without it.
2. Write `connect()`. Override `read_only()` if the database can refuse changes, for example with a read-only transaction. Override `send()` or `execute_query()` if the library runs or reads in its own way.
3. Add one line to `REGISTRY` in `errorengine/sources/db_drivers/__init__.py`, and the package to `requirements-drivers.txt`, with its size and what it needs. In `docs/configuration.md` add a row to the table of the drivers, and a point to the list of what each database does below the check. A test compares both with the declarations.
4. Add how it reads a query to the tests of the check in `tests/test_security.py`. If the database runs in a container, add the server to `tests/test_real_databases.py` and to CI.

## Adding a type of channel

1. Write `errorengine/notifications/channels/<name>.py` with a subclass of `ChannelType`, from `base.py` in the same folder. For a service that takes a JSON message at the webhook address of the channel, like Teams and Slack, use `CardChannel`. Declare:
   - `name`, saved as the type of the channel, `label`, for the list of types, and `short_name`, for its badge and the title of its settings;
   - `icon`, from Bootstrap Icons, `color`, and `tint`, the background of the icon. White must be readable on `color`, and `color` on white: a test measures the contrast;
   - `fields`, the settings that its form asks for. Those marked `secret` are saved encrypted and never shown again. A name that is secret in one type, like `url` of the webhook, is secret in all of them, and a test checks it;
   - `guide`, its card in the setup guide of the channel list. Its HTML has no `style` attribute.
2. Write `read_form()`, which reads the settings and says what is wrong with them, and `send()`, which writes a `Message` in its own way and returns a `Sent`. A `CardChannel` writes `card()` instead of `send()`.
   - `send()` gets everything: new errors, reminders, alerts and the test. If `message.link` is not empty, add it.
   - `Sent.permanent` means that the server refused for good, for example because the address does not exist. ErrorEngine does not try again.
   - Send JSON to an address that the user chooses with `send_json()`. It refuses the addresses that ErrorEngine does not call, follows no redirect, and keeps the address and the headers out of the messages.
   - For any other request, `failed()` makes a `Sent` of one that gets no answer, and keeps the secrets you give it out of the message.
3. Add one line to `REGISTRY` in `errorengine/notifications/channels/__init__.py`. The pages, the encryption and the notifications read the declarations.
4. Add everything it sends to `TestWhatEachTypeSends` in `tests/test_notifications.py`.

## Updating a package

Every package has a fixed version, and so does every package that those need, in the last part of `requirements.txt`. Two installations are then the same.

To update one, change its version, install the files in a new virtual environment and run `tests/test_requirements.py`, which says what is missing and what is no longer needed. The new version must have a build for Windows, Linux and macOS on every supported Python, because users have no compiler. For a database driver, read the next section too.

## Plain values

Every driver passes the values of a row through `plain_value()` in `errorengine/sources/db_drivers/base.py`. A number has one form whatever the type of its column (12.000 and 12.0 are 12), a date is in ISO 8601, a number that JavaScript would change is text, and binary data is `<binary>`.

ErrorEngine compares the key fields of the open errors in this form. If a driver, or a new version of its library, gives another value for the same data, the open errors are resolved and come back as new ones, and everybody is notified again. Before you change either of them, compare the plain values of every type before and after.

## JavaScript and styles

The templates and the static files are in `errorengine/pages/`.

1. The script of a page is a file in `static/js/pages` with the name of its template, which loads it in `{% block extra_js %}`. What several pages use is in `static/js/app.js`. The HTML has no JavaScript, neither in `<script>` nor in attributes like `onclick`: a test fails on it.
2. A button names its action in `data-action`, and a field in `data-change`. The values that the action needs are other `data-` attributes of the same element. `app.js` finds the action in `actions`, and a page can add its own. When a script needs values from Jinja, put them in `data-` attributes, or in a `<script type="application/json">`, which does not run.
3. The HTML has no `style` attribute, even when a script writes it: use a class in `static/css/app.css`. If a script computes a size, it can set `element.style`.
4. Every text must be readable on its background, and every button must work with the keyboard. `tests/test_contrast.py` measures the colors.
5. A window is a `<dialog class="modal">`, opened with `data-action="modal-open"`: the browser keeps the keyboard inside it, and closes it with Esc.
6. On a phone the rows of a table with the class `table-cards` become cards. Give each cell a `data-label`, and `data-empty` when it has nothing to show there.
7. Every response has the Content-Security-Policy of `errorengine/app.py`, which allows only the files of ErrorEngine. `tests/test_browser.py` opens every page in Chromium, uses its buttons and its fields, and fails on any error in the console. Add what your page or button does. To run it, install `pip install playwright==1.63.0`, then `python -m playwright install chromium`. Without them it is skipped.

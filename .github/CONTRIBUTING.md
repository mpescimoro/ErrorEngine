# Contributing

## Setting up

```bash
git clone https://github.com/mpescimoro/ErrorEngine.git
cd ErrorEngine
python3 -m venv venv
venv/bin/pip install -r requirements-dev.txt
venv/bin/python -m pytest
```

On Windows `py -3 -m venv venv`, then `venv\Scripts\pip` and `venv\Scripts\python`. The tests need no database and no network; those of the pages also need a browser (below, JavaScript and styles of the pages). CI runs them on every supported Python, with the checks of `.github/workflows/ci.yml`: before a pull request, also `venv/bin/flake8 --select=E9,F,W1,W2,W3,W6 --exclude=venv,.venv,static .`

`flask --app errorengine.app run --debug --no-reload` starts Flask's development server, with its debugger, on this computer only: it reads the same `.env`, which the first start of `serve.py` writes. Without `--no-reload` two copies would run, each with its scheduler.

## Where the code is

In the root, only what installs and starts ErrorEngine: `serve.py`, the server and its commands, which `start.bat` and `start.sh` run once Python is ready; `requirements.txt` and `requirements-drivers.txt`, the packages; `Dockerfile` and `compose.yaml`. The code is in `errorengine/`, whose `__init__.py` names the folders it uses:

- `app.py`: creates the app, with its settings, the headers of every response and the scheduler
- `config.py`: the settings, from `.env`; `first_start.py`, those a new installation writes there, and the commands for a new password and a new key
- `backup.py`: the copy of the internal database and its return in place
- `version.py`: the version
- `models.py`: the tables of the internal database; `migrations.py`, the numbered changes to it
- `auth.py`: the sign-in, the API token of the scripts and the check of the CSRF token
- `encryption.py`: the passwords and tokens saved encrypted; `form_secrets.py`, the secrets of the forms, which the pages never get back
- `monitor_service.py`: runs a query, turns its rows into errors and notifies them
- `scheduler.py`: every minute, the queries to run; `jobs.py`, Run now and Test in the background
- `cleanup_service.py`: deletes the logs of the runs and of the emails, and the resolved errors, older than `config.py` keeps them
- `utils.py`: the time zone, secrets out of messages, small helpers
- `sources/`: where the rows come from. `data_sources.py`, a database connection or an HTTP source; `db_drivers/`, a driver for each database, with `reading.py`, how each one reads the text of a query, and `jvm.py`, the Java of IBM i
- `notifications/`: where the errors go. `notification_service.py`, to the channels; `email_service.py`; `routing_service.py`, the routing rules, and `regex_process.py`, their regular expressions in a process of their own; `notification_pause.py`, the pause for planned work; `channels/`, a file for each type of channel
- `pages/`: the pages and the API. `routes/`, with `web.py` for the pages and `api.py` for the API; `validators.py`, what the API accepts; `templates/`, with `email/`, the email templates; `static/`, scripts, styles, images and the libraries the pages use

Outside the code: `docs/`, with the ROADMAP; `tests/`, where `edges.py` names the modules the tests patch; `lib/`, for `jt400.jar`; and, not in git, `.env`, `instance/` with the internal database and `logs/`.

## Adding a database driver

1. Write `errorengine/sources/db_drivers/<name>.py` with a subclass of `DatabaseDriver` (`base.py` in the same folder). Declare what differs from the defaults there:
   - `label`, as the connection form and the documentation show it, and `default_port`;
   - the fields of the form: `network`, `port_field`, `credentials`, `database_label` and `database_help`;
   - `library`, the module it connects with, imported only in `connect()` so the driver stays known when it is missing, and `package`, what pip installs, as `requirements-drivers.txt` names it; where it needs more than that, `needs()` and `guide`, the page that says what to do;
   - `semicolon_free`, the fields the driver joins into the text of the connection;
   - `reading`, how the database reads the text of a query (`reading.py`): where its strings, names and comments begin and end, and the words its read statements start with. Every driver declares it: a test fails without it.
2. Write `connect()`. Override `read_only()` where the database can refuse changes, as a read-only transaction; `session_reading()` where a setting of the server changes how it reads the text, as `sql_mode` on MySQL; `send()` or `execute_query()` where the library runs or reads in its own way.
3. Add one line to `REGISTRY` in `errorengine/sources/db_drivers/__init__.py`, the package to `requirements-drivers.txt`, with its size and what it needs, a row to the table of drivers in `docs/configuration.md` and a point to the list below it, on what stops a change past the check on that database: a test compares the table with the declarations, and looks for the point.
4. Add the cases of its reading to the tests of the check in `tests/test_security.py`, and, where the database runs in a container, the server to `tests/test_real_databases.py` and to CI.

## Adding a type of channel

1. Write `errorengine/notifications/channels/<name>.py` with a subclass of `ChannelType` (`base.py` in the same folder), or of `CardChannel` for a service that takes a JSON message at the webhook address of the channel, as Teams and Slack do. Declare:
   - `name`, saved as the type of the channel; `label`, in the list of types of the form, and `short_name`, on its badge and in the title of its settings; `icon` (a Bootstrap icon), `color`, and `tint` behind the icon in the setup guide (CSS colors, which reach the pages through `/channel-types.css`);
   - `fields`, the settings its form asks for (`Field`): the `secret` ones are saved encrypted and never shown again, the others are saved in clear. The names in clear are one list for all the types, so a name secret in a type, as `url` of the webhook, stays secret in every other: a test checks it;
   - `guide`, its card in the setup guide of the channel list: the HTML of its steps has no `style` attribute, and its links take the color of the type.
2. Write `read_form()`, which reads the settings typed and says what is wrong with them, and `send()`, which writes a `Message` its own way and says how it went with a `Sent`; a `CardChannel` writes `card()` instead. `Sent.permanent` says that the server refused for good, as a wrong address: it is not tried again. An address that the form lets the user choose goes through `forbidden_destination()` first; no request follows a redirect (`allow_redirects=False`, `redirect_refusal()`), and a request that fails becomes a `Sent` with `failed()`, which keeps the secrets of the channel out of its message. New errors, reminders, the messages of the service and the test all go through `send()`; the counters of a channel count the notifications only.
3. Add one line to `REGISTRY` in `errorengine/notifications/channels/__init__.py`: the pages, the encryption of the settings and the notifications read the declarations.
4. Add what it sends, whole, to `TestWhatEachTypeSends` in `tests/test_notifications.py`.

## Updating a package

Every package is pinned to a version, and so is what the packages need, in the last part of `requirements.txt`: two installations are the same, and one that worked works again. To update one, change its version, install the files in a new virtual environment and compare: `tests/test_requirements.py` says what is missing, or no longer needed. It must have a build ready for Windows, Linux and macOS on every supported Python, as nobody has a compiler at hand. For a database driver, see also Plain values, below.

## Plain values

Every driver gives the values of a row through `plain_value()` in `errorengine/sources/db_drivers/base.py`: a number in one form whatever the type of the column (12.000 and 12.0 are 12), dates and times in ISO 8601, a number that JavaScript would change as text, binary data as `<binary>`, the rest as text.

The key fields of an open error are compared in this form. A driver, or a new version of its library, that gives another value for the same data changes the identity of the open errors: they are resolved, and come back as new errors, notified again. Before changing a driver or its library, compare the plain values it gives for every type, before and after.

## JavaScript and styles of the pages

The templates and the static files are in `errorengine/pages/`.

1. The script of a page is a file in `static/js/pages`, named after its template and loaded by it in `{% block extra_js %}`, after `static/js/app.js`; what more pages use stays in `app.js`. No JavaScript in the HTML, as `<script>` with code or `onclick` and the other `on...` attributes: a test fails on it.
2. A button says what it does in `data-action`, a field what its change does in `data-change`, and the values the action needs are `data-` attributes of the same element: `app.js` runs the action of that name from `actions`, to which a page adds its own. Values from Jinja that a script needs go in `data-` attributes, or in a `<script type="application/json">` block, which is data and does not run.
3. No `style` attribute either, in the templates or in the HTML the scripts write: the look is a class in `static/css/app.css`. A size a script computes goes through `element.style`, which the policy allows; the color of a type of channel comes from its declaration, through the sheet `/channel-types.css`. A test fails on a `style` attribute.
4. Every response has the Content-Security-Policy of `errorengine/app.py`, which allows only the files of the app. `tests/test_browser.py` opens every page in Chromium with that policy, signed in, and uses the buttons and fields, failing on an error in the console or a breach of the policy: add what a new page or button does. To run it: `pip install playwright==1.63.0` and `python -m playwright install chromium`; without them it is skipped.

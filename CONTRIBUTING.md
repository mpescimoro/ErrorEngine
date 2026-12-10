# Contributing

## Adding a database driver

1. Write `db_drivers/<name>.py` with a subclass of `DatabaseDriver` (`db_drivers/base.py`). Declare what differs from the defaults there:
   - `label`, as the connection form and the documentation show it, and `default_port`;
   - the fields of the form: `network`, `port_field`, `credentials`, `database_label` and `database_help`;
   - `library`, the module it connects with, imported only in `connect()` so the driver stays known when it is missing, and `package`, what pip installs, as `requirements.txt` names it;
   - `semicolon_free`, the fields the driver joins into the text of the connection;
   - `reading`, how the database reads the text of a query (`db_drivers/reading.py`): where its strings, names and comments begin and end, and the words its read statements start with. Every driver declares it: a test fails without it.
2. Write `connect()`. Override `read_only()` where the database can refuse changes, as a read-only transaction; `session_reading()` where a setting of the server changes how it reads the text, as `sql_mode` on MySQL; `send()` or `execute_query()` where the library runs or reads in its own way.
3. Add one line to `REGISTRY` in `db_drivers/__init__.py`, the package to `requirements.txt`, a row to the table of drivers in `docs/configuration.md` and a point to the list below it, on what stops a change past the check on that database: a test compares the table with the declarations, and looks for the point.
4. Add the cases of its reading to the tests of the check in `tests/test_security.py`, and, where the database runs in a container, the server to `tests/test_real_databases.py` and to CI.

## Adding a type of channel

1. Write `channels/<name>.py` with a subclass of `ChannelType` (`channels/base.py`), or of `CardChannel` for a service that takes a JSON message at the webhook address of the channel, as Teams and Slack do. Declare:
   - `name`, saved as the type of the channel; `label`, in the list of types of the form, and `short_name`, on its badge and in the title of its settings; `icon` (a Bootstrap icon), `color`, and `tint` behind the icon in the setup guide;
   - `fields`, the settings its form asks for (`Field`): the `secret` ones are saved encrypted and never shown again, the others are saved in clear. The names in clear are one list for all the types, so a name secret in a type, as `url` of the webhook, stays secret in every other: a test checks it;
   - `guide`, its card in the setup guide of the channel list.
2. Write `read_form()`, which reads the settings typed and says what is wrong with them, and `send()`, which writes a `Message` its own way and says how it went with a `Sent`; a `CardChannel` writes `card()` instead. `Sent.permanent` says that the server refused for good, as a wrong address: it is not tried again. New errors, reminders, the messages of the service and the test all go through `send()`; the counters of a channel count the notifications only.
3. Add one line to `REGISTRY` in `channels/__init__.py`: the pages, the encryption of the settings and the notifications read the declarations.
4. Add what it sends, whole, to `TestWhatEachTypeSends` in `tests/test_notifications.py`.

## Plain values

Every driver gives the values of a row through `plain_value()` in `db_drivers/base.py`: a number in one form whatever the type of the column (12.000 and 12.0 are 12), dates and times in ISO 8601, a number that JavaScript would change as text, binary data as `<binary>`, the rest as text.

The key fields of an open error are compared in this form. A driver, or a new version of its library, that gives another value for the same data changes the identity of the open errors: they are resolved, and come back as new errors, notified again. Before changing a driver or its library, compare the plain values it gives for every type, before and after.

# Email templates

ErrorEngine writes its emails with a template, which you can replace for each query.

## Choosing the template

Write one of these in the **Email template** field of the query:

| Field | Template |
|-------|----------|
| *(empty)* | The default one, `errorengine/pages/templates/email/default.html` |
| `{orders}` | The file `orders.html` in the same folder. Its name can have letters, digits, `-` and `_` |
| HTML code | The code itself |

To make your own, copy `default.html` in its folder with another name and change the copy. An update of ErrorEngine does not touch it. With Docker the templates are part of the image, so run `docker compose up -d` after a change.

**Send sample email**, below the field, sends you the email as the form is now, before you save. The rows are those of **Test query**, or the latest errors of the query. If the template has a mistake, the message says which one. Notifications with a template that does not work go out with the default one.

## Variables

Templates are written in [Jinja](https://jinja.palletsprojects.com/templates/) and can use these variables:

| Variable | Content |
|----------|---------|
| `query_name` | Name of the query |
| `query_description` | Description of the query |
| `check_time` | Time of the check, in UTC |
| `error_count` | Number of errors, with those not listed |
| `errors` | The errors to list. Each one is a dictionary, from the name of a column to its value |
| `errors_not_listed` | How many errors are not in `errors`, because they are more than `EMAIL_MAX_ROWS` |
| `attachment` | Name of the CSV file attached to the email, or empty |
| `columns` | Names of the columns, in the order of the query |
| `email_type` | `new_errors` or `reminder` |
| `link` | Address of the errors in ErrorEngine, or empty without [`ERRORENGINE_URL`](notifications.md#links-to-errorengine) |

This is a complete template:

```jinja
<h2>{{ query_name }}: {{ error_count }} errors</h2>
<p>Checked on {{ check_time|localtime('%d/%m/%Y %H:%M') }}</p>
<table>
  <tr>{% for c in columns %}<th>{{ c }}</th>{% endfor %}</tr>
  {% for e in errors %}
  <tr>{% for c in columns %}<td>{{ e[c] }}</td>{% endfor %}</tr>
  {% endfor %}
</table>
{% if errors_not_listed %}<p>+ {{ errors_not_listed }} more</p>{% endif %}
{% if link %}<p><a href="{{ link }}">Open in ErrorEngine</a></p>{% endif %}
```

The filter `localtime` converts a date to the time zone of `TIMEZONE`. The values are escaped automatically, so HTML in them shows as text. Templates cannot reach the settings, the files or the rest of the program.

## Subject

The **Email subject** field can contain `{query_name}` and `{error_count}`. Anything else in braces is sent as you wrote it, and saving the query points it out. A number can have a format, as in `{error_count:03d}`.

An empty field gives `[ErrorEngine] New errors: {query_name}`. Reminders start with `[REMINDER]`.

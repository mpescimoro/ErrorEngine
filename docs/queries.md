# Queries

A query tells ErrorEngine what to read, how often, and which rows are the same error. Create one from **Queries** → **New query**. If it is your first one, start from [your first monitor](getting-started.md).

## Reading a database

Write one `SELECT` that returns the problems, and nothing when all is well. Each row is one error.

- Return the columns that help whoever gets the notification, with the most important ones first. Chats show only the first 300 characters of an error.
- Give every column its own name. `SELECT *` over two tables can return two columns called `ID`, and the check fails: rename one of them with `AS`.
- When you read a log table, look further back than the interval of the query, for example 30 minutes with a check every 15. A row written while a check runs is then found by the next one, and the key fields keep it from being notified twice.
- On Oracle, write the schema before the name of the table: `SELECT * FROM MYSCHEMA.ORDERS WHERE STATUS = 'ERROR'`.
- Use a database user that can only read. ErrorEngine refuses a query that changes data, unless [the connection allows it](configuration.md#statements-that-change-data).

**Test query** shows the first rows, and how many errors the query finds.

## Reading an HTTP address

With the source type **HTTP/REST**, ErrorEngine calls an address, with GET or POST, that answers with a list in JSON. Each object of the list is one error:

```json
{"data": {"items": [
  {"id": 17, "customer": "Rossi", "status": "failed"},
  {"id": 21, "customer": "Bianchi", "status": "failed"}
]}}
```

| Field | For this answer |
|-------|-----------------|
| **URL** | `https://api.example.com/orders?status=failed` |
| **JSON response path** | `data.items`, the place of the list. Leave it empty when the answer is the list itself |
| **Key fields** | `id` |

- The address must return only the problems, because there is no SQL to choose the rows: filter in the URL.
- ErrorEngine reads a single answer. If the API gives its rows in pages, ask for enough of them in the URL, for example with `&limit=500`.
- **Authentication** sends a token, an API key (in a header or in the URL) or a user name and password. Any other header goes in **Headers**.
- An empty list means that there are no problems. An HTTP error, or an answer that is not a list of objects, makes the check fail, and the open errors stay as they are.

**Test source** reads the address with the fields as you typed them, before you save.

## Key fields

The key fields tell one error from another. When a row comes back with the same values in them, it is the same error, and it is not notified again.

| Errors | Key fields |
|--------|------------|
| Orders | `ORDER_ID` |
| Log entries | `LOG_ID`, or `TIMESTAMP, MESSAGE` |
| Stock | `WAREHOUSE, PRODUCT_CODE` |

- Rows with the same values in the key fields count as one error. **Test query** and **Run now** say when that happens. If those rows are different problems, add a column to the key fields.
- The other columns can change, for example a status. The error stays the same, and shows its latest row.
- You can change the key fields later. The open errors are not notified again, and those that become the same error are merged into the oldest one.
- In a database, `12` and `12.000` are the same number, so they are the same error. An empty text and NULL are different.
- Binary columns, such as `bytea` or `BLOB`, cannot be key fields. Turn them into text in the query, for example into hexadecimal.

## Schedule

| Setting | What it does |
|---------|--------------|
| **Check interval** | From 1 minute to 24 hours. It must divide the day into equal parts, so 45 minutes works and 50 does not |
| **First run at** | The first check of the day. The others follow at every interval, until midnight |
| **Time window** | Checks run only between **From** and **To** |
| **Active days** | Checks run only on these days |

For example, a query that starts at 06:00 and runs every 8 hours is checked at 06:00, 14:00 and 22:00.

- The times are in the time zone of `TIMEZONE`, which the form shows.
- A window that opens later than **First run at** begins with a check of its own. From 00:05 every 15 minutes, in a window from 08:00 to 18:00, the checks are at 08:00, 08:05, 08:20 and so on.
- A window can cross midnight, such as 22:00 to 06:00. The hours after midnight belong to the day it opened, so the night of an active Friday ends on Saturday morning.
- When the clocks change, a daily check at 08:00 stays at 08:00. Queries that run every hour or more often keep their rhythm.

**Run now** checks a query immediately, even outside its window.

## When an error is resolved

An error is resolved at the first check that does not return its row. If the row comes back later, it is a new error and is notified again.

For data that comes and goes, set **Resolved after** to more checks. The error then stays open until its row has been missing for that many checks in a row. If the row comes back before, it is still the same error and nobody is notified. A check that fails does not count.

**Resolve** closes an error by hand. Use it when the cause is fixed: if the query still returns the row, the next check opens the error again and notifies it.

**Assign** and **Ignore** leave an error open:

- **Assign** records who is working on it, and stops its reminders.
- **Ignore** takes it out of the list and of the counts, and nothing more is sent for it. The errors page shows the ignored ones apart, where **Stop ignoring** brings one back.

Both last until the error is resolved.

## Reminders

With **Enable reminders**, an error that is still open is sent again at every **Interval**, up to **Max reminders** times. Reminders go out during the checks, so they cannot be more frequent than the query. An error whose row is missing, while it waits for **Resolved after**, sends none.

## When a source cannot be read

The query shows **Failing**, its open errors stay as they are, and it is tried again after 1, 2, 4, 8 minutes and so on. The wait never exceeds an hour, nor the interval of the query. Saving the query, or **Run now**, tries it at once.

After 3 failed checks in a row ErrorEngine sends [an alert](notifications.md#alerts-about-errorengine-itself), and a second message when the query works again.

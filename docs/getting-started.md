# Your first monitor

In this guide ErrorEngine watches itself: a query finds the queries that have not run for 24 hours. You need ErrorEngine running, see the [Quick start](../README.md#quick-start).

## 1. Create a database connection

Go to **DB connections** → **New connection**.

| Field | Value |
|-------|-------|
| Connection name | ErrorEngine SQLite |
| Database type | SQLite |
| File path | The one that **Settings** shows under Internal database, such as `C:\ErrorEngine\instance\errorengine.db` |

Click **Test connection**, then save.

## 2. Create a query

Go to **Queries** → **New query**.

| Field | Value |
|-------|-------|
| Query name | Stuck queries |
| Database connection | ErrorEngine SQLite |
| Check interval | 12 hours |
| Key fields | `id` |

Write this in **SQL query**:

```sql
SELECT id, name, last_check_at
FROM monitored_queries
WHERE is_active = 1
  AND COALESCE(last_check_at, created_at) < datetime('now', '-24 hours')
```

Each row it returns is one error. The key field tells one error from another: a row with the same `id` at the next check is the same error, and is not notified again.

## 3. Test it

Click **Test query**. It returns no rows, because every query is running.

## 4. Choose who is told, and save

Write your address in **Recipients**, or tick a channel. An address needs the email settings, and a channel has to be created first: see [Notifications](notifications.md). With neither of them, the errors show only in the pages.

Save. The query now runs by itself every 12 hours, and **Run now** runs it immediately.

## 5. See an error come and go

Edit the query, replace its SQL with `SELECT 1 AS id, 'Try' AS name`, save, and click **Run now**. The error shows on the **Dashboard**, and is sent to whoever you chose.

Then put the first SQL back, save, and click **Run now** again. The row is gone, so the error is resolved.

## Next steps

- [Queries](queries.md) explains how to read your own databases and HTTP addresses, how to choose the key fields, and the schedules.
- [Notifications](notifications.md) explains email, Teams, Slack, Telegram and webhooks.
- [Installation](installation.md) explains how to start ErrorEngine with the computer, open it from the others, update it and back it up.

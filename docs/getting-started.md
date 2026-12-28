# Getting Started

Your first monitor: ErrorEngine watching itself, to find active queries that have not run for 24 hours. You need ErrorEngine running, see the [Quick start](../README.md#quick-start).

## 1. Create a database connection

Go to **DB connections** → **New connection**

| Field | Value |
|-------|-------|
| Connection name | ErrorEngine SQLite |
| Database type | SQLite |
| File path | The one that **Settings** shows under Internal database, e.g. `C:\ErrorEngine\instance\errorengine.db` |

Click **Test connection**, then save.

## 2. Create a query

Go to **Queries** → **New query**

| Field | Value |
|-------|-------|
| Query name | Stuck queries |
| Database connection | ErrorEngine SQLite |
| Check interval | 12 hours |

**SQL query:**
```sql
SELECT id, name, last_check_at
FROM monitored_queries
WHERE is_active = 1
  AND COALESCE(last_check_at, created_at) < datetime('now', '-24 hours')
```

**Key fields:** `id`

Each row is one error. Key fields identify it: if the same `id` comes back at the next run, it is the same error and is not notified again. When the row disappears, the error is resolved.

## 3. Test

Click **Test query**. If the scheduler works, the query returns no rows.

## 4. Add recipients and save

Enter your email in **Recipients**, or choose a notification channel, then save. **Send sample email** shows the email before saving. The query runs by itself at every interval; **Run now** runs it immediately.

## 5. See an error come and go

Give the query something to find: replace its SQL with `SELECT 1 AS id, 'Try' AS name`, save, and click **Run now**. The error is on the **Dashboard**, and is notified. Then put the SQL of before back and run it again: the row is gone, and the error is resolved.

---

## Tips

### Choosing key fields

Pick the columns that identify each problem:

| Errors | Key fields |
|--------|------------|
| Orders | `ORDER_ID` |
| Log entries | `LOG_ID`, or `TIMESTAMP, MESSAGE` |
| Stock | `WAREHOUSE, PRODUCT_CODE` |

Rows with the same values in the key fields count as the same error, and **Test query** says when some do; an empty value and NULL are different values, and a number is the same in any form, `12.000` or `12`. Changing them later keeps the open errors: their identity follows the new key fields and nothing is notified again; errors that become the same one are merged into the oldest. Two columns with the same name, as `SELECT *` over two tables can give, make the query fail: give each its own name with `AS`. A key field with binary data, as a `bytea` or a `BLOB`, makes the check fail too, as its values cannot be read: turn it into text in the query, as hexadecimal.

### A good monitor query

- Returns rows only when there is a problem, one row per problem
- Has the columns that help whoever gets the notification
- Reads data only: use a read-only database user. Statements that change data run only on a connection that allows them, see [Configuration](configuration.md#database-drivers)

### Oracle

Prefix tables with the schema: `SELECT * FROM MYSCHEMA.ORDERS WHERE STATUS = 'ERROR'`.

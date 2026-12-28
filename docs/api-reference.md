# API Reference

All endpoints return JSON and need a login: the browser session, or for scripts the token set in `ERRORENGINE_API_TOKEN` (see [Configuration](configuration.md#sign-in)). Only `/api/health` is open, for external monitors. A failure is JSON too, with its HTTP status: `{"error": "not_found", "message": "..."}`.

Every date is in UTC, in the form `2026-11-13T17:00:00Z`.

With the token, scripts can read and send the POST and DELETE requests in the table below, which run and test what is saved, resolve errors, set their state and pause the notifications. The other requests that change something are made by the pages, to change the configuration, try SQL or a server typed in a form, send test emails or clean up: they need the browser session, and the token gets 403.

With the browser session, the requests that change something also need the CSRF token of the page, in the `X-CSRF-Token` header: the pages of ErrorEngine send it. With the API token it is not needed.

## Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/health` | Server status: 200 when working (`busy` when a query has waited more than a minute for a free thread), 503 when the internal database or the scheduler is down, or when some queries are due and not checked (`queries_late` says how many). Without login only the status; with login or token also version, counts and `notifications_paused_until`, the end of a pause of the notifications (null when not paused) |
| GET | `/api/queries` | List queries |
| GET | `/api/queries/{id}/status` | Status of a query |
| POST | `/api/queries/{id}/run` | Run a query now, in the background: answers at once with `{"job": "..."}`, and `/api/jobs/{id}` gives the result. While it runs, another run of the same query gets the same job |
| POST | `/api/queries/{id}/test` | Read the source of a query without recording errors or sending notifications, in the background as `run`: columns, row count and the first 5 rows |
| GET | `/api/jobs/{id}` | The result of a `run` or a `test`, by its `job`: `{"status": "running"}`, then `{"status": "done", "result": {...}}`, or `{"status": "failed", "message": "..."}`. Kept 10 minutes after it ends, then 404 |
| POST | `/api/queries/{id}/routing/test` | Recipients the routing rules choose for the active errors of the query (up to 10), or for the ones in the body: `{"errors": [{"FIELD": "value"}]}`; `errors` in the answer gives, for each, the rules it matches, its recipients and its channels |
| GET | `/api/errors` | Active errors, the ignored ones apart (`?query_id=` for one query; `?state=assigned` or `?state=ignored` for those in that state) |
| POST | `/api/errors/{id}/resolve` | Mark an error as resolved; one already resolved keeps its time |
| POST | `/api/errors/{id}/state` | Put an active error in a state: `{"state": "assigned", "assigned_to": "name"}` (someone is on it), `{"state": "ignored"}` (out of the lists and counts), `{"state": null}` (back to an open error). Both states stop the reminders |
| GET | `/api/notifications/pause` | Whether the notifications are paused: `{"paused": true, "until": "...Z"}` |
| POST | `/api/notifications/pause` | Pause the notifications for planned work, from now: `{"minutes": 120}`, up to 4320 (3 days); again while paused, a new end. The checks go on; what they find is sent at the end, if still open |
| DELETE | `/api/notifications/pause` | End the pause now: what it held goes out within a minute |
| GET | `/api/stats/overview?days=7` | Error statistics (`&query_id=` for one query); `days` from 1 to 365 |
| GET | `/api/stats/timeline?days=14` | Errors per day, today included (`&query_id=` for one query); `days` from 1 to 365 |
| GET | `/api/scheduler/next` | Next scheduled check |
| GET | `/api/connections` | Active database connections |
| POST | `/api/connections/{id}/test` | Test a connection, as saved |
| GET | `/api/channels` | Active notification channels |
| POST | `/api/channels/{id}/test` | Send a test message |

## Examples

```bash
TOKEN=your-api-token

# Active errors
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/errors

# Run query 1 now: the answer is a job, whose result comes when the check ends
JOB=$(curl -s -X POST -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/queries/1/run \
      | python3 -c 'import json, sys; print(json.load(sys.stdin)["job"])')
until curl -s -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/jobs/$JOB \
      | python3 -c 'import json, sys; job = json.load(sys.stdin); sys.exit(1) if job["status"] == "running" else print(job)'
do sleep 2; done

# What the source of query 1 returns now: a job too, read the same way
curl -X POST -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/queries/1/test

# Who the routing rules of query 1 notify for a critical error
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"errors": [{"SEVERITY": "CRITICAL"}]}' http://localhost:5000/api/queries/1/routing/test

# Pause the notifications for 2 hours of planned work, then end the pause
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"minutes": 120}' http://localhost:5000/api/notifications/pause
curl -X DELETE -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/notifications/pause

# Statistics of the last 7 days
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/stats/overview?days=7"

# Health check (no token)
curl http://localhost:5000/api/health
```

In PowerShell:

```powershell
$headers = @{ Authorization = 'Bearer your-api-token' }

# Active errors
Invoke-RestMethod http://localhost:5000/api/errors -Headers $headers

# Pause the notifications for 2 hours of planned work, then end the pause
$pause = 'http://localhost:5000/api/notifications/pause'
Invoke-RestMethod $pause -Method Post -Headers $headers -ContentType application/json -Body '{"minutes": 120}'
Invoke-RestMethod $pause -Method Delete -Headers $headers
```

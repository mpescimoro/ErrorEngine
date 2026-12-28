# API

The API lets scripts read ErrorEngine and run what is already configured in it. Every answer is JSON, and every date is in UTC (`2026-11-13T17:00:00Z`).

A script sends the token of [`ERRORENGINE_API_TOKEN`](configuration.md#scripts) in the `Authorization` header:

```bash
curl -H "Authorization: Bearer your-api-token" http://localhost:5000/api/errors
```

`/api/health` is the only address that works without a token.

A request that fails has an HTTP status that says so and a body such as `{"error": "not_found", "message": "..."}`. The token can only do what is listed here. Everything else, such as changing the configuration, needs the pages, and the answer is 403.

## Endpoints

### Errors

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/errors` | The active errors, without the ignored ones. Add `?query_id=1` for one query, `?state=assigned` or `?state=ignored` for one state |
| POST | `/api/errors/{id}/resolve` | Resolves an error |
| POST | `/api/errors/{id}/state` | Changes the state of an error: `{"state": "assigned", "assigned_to": "name"}`, `{"state": "ignored"}`, or `{"state": null}` to open it again |

### Queries

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/queries` | The queries |
| GET | `/api/queries/{id}/status` | The state of a query |
| POST | `/api/queries/{id}/run` | Runs a query now, see [Jobs](#jobs) |
| POST | `/api/queries/{id}/test` | Reads the source of a query without recording or notifying anything, see [Jobs](#jobs). The result has the columns, the number of rows and the first 5 rows |
| POST | `/api/queries/{id}/routing/test` | Shows who would get the active errors of a query, or those in the body: `{"errors": [{"FIELD": "value"}]}` |
| GET | `/api/scheduler/next` | The next check |

### Jobs

Running or testing a query can take minutes, so both answer immediately with the id of a job: `{"job": "..."}`. If the query is already running, you get the job of that run.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/jobs/{id}` | `{"status": "running"}`, then `{"status": "done", "result": {...}}` or `{"status": "failed", "message": "..."}` |

A job disappears 10 minutes after it ends.

### Connections and channels

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/connections` | The active database connections |
| POST | `/api/connections/{id}/test` | Tests a connection |
| GET | `/api/channels` | The active channels |
| POST | `/api/channels/{id}/test` | Sends a test message to a channel |

### Pause

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/notifications/pause` | Whether the notifications are paused: `{"paused": true, "until": "..."}` |
| POST | `/api/notifications/pause` | Pauses them from now: `{"minutes": 120}`, up to 4320 (3 days). If they are already paused, this sets a new end |
| DELETE | `/api/notifications/pause` | Ends the pause |

[Planned work](notifications.md#planned-work) says what a pause does.

### Statistics and health

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/stats/overview?days=7` | Totals of the last days, from 1 to 365. Add `&query_id=1` for one query |
| GET | `/api/stats/timeline?days=14` | Errors of each day, with the same parameters |
| GET | `/api/health` | Whether ErrorEngine works, see [External monitoring](configuration.md#external-monitoring). With the token, also its version, some counts and the end of a pause |

## Examples

Run query 1 and wait for its result:

```bash
TOKEN=your-api-token
JOB=$(curl -s -X POST -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/queries/1/run \
      | python3 -c 'import json, sys; print(json.load(sys.stdin)["job"])')
until curl -s -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/jobs/$JOB \
      | python3 -c 'import json, sys; job = json.load(sys.stdin); sys.exit(1) if job["status"] == "running" else print(job)'
do sleep 2; done
```

Pause the notifications for 2 hours, then end the pause:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"minutes": 120}' http://localhost:5000/api/notifications/pause
curl -X DELETE -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/notifications/pause
```

Ask who would get a critical error of query 1:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"errors": [{"SEVERITY": "CRITICAL"}]}' http://localhost:5000/api/queries/1/routing/test
```

The same pause in PowerShell:

```powershell
$headers = @{ Authorization = 'Bearer your-api-token' }
$pause = 'http://localhost:5000/api/notifications/pause'
Invoke-RestMethod $pause -Method Post -Headers $headers -ContentType application/json -Body '{"minutes": 120}'
Invoke-RestMethod $pause -Method Delete -Headers $headers
```

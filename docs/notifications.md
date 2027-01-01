# Notifications

A new error is notified once, by [email](#email) and to the [channels](#channels) of its query. You can use both, one of them, or neither: errors always show in the pages of ErrorEngine. Those found before you add a recipient or a channel are not sent later.

Each query has its own recipients and channels. [Routing rules](routing-rules.md) can choose among them from the content of each error, and [reminders](queries.md#reminders) repeat the notification while the error stays open.

## Email

ErrorEngine sends email through an SMTP server or through Microsoft 365. **Settings** shows which one it uses, and **Send test email** tries it.

### SMTP server

Any provider works, such as your own mail server, Gmail, Amazon SES or Brevo. The settings go in `.env`:

```
MAIL_SERVER=smtp.example.com
MAIL_PORT=587
MAIL_USERNAME=alerts@example.com
MAIL_PASSWORD=the-password
```

The connection is encrypted with STARTTLS, or with SSL on port 465. ErrorEngine always checks the certificate, so write in `MAIL_SERVER` the name it is issued to, not an IP address. A server with a certificate of your company needs [`MAIL_CA_FILE`](configuration.md#internal-certificates) too.

Gmail needs an app password, which you can create after turning on 2-Step Verification.

### Relay without login

Leave `MAIL_USERNAME` empty and set `MAIL_DEFAULT_SENDER`. An internal relay expects this, and so does a Microsoft 365 connector that recognizes your server by its IP address. For the connector, `MAIL_SERVER` is the MX address of your domain (`…mail.protection.outlook.com`) and `MAIL_PORT` is `25`.

If the relay does not support encryption, `MAIL_SECURITY=none` sends the emails unencrypted. Use it only on the internal network. ErrorEngine never sends a password without encryption.

### Microsoft 365

Microsoft is turning off SMTP with a password, starting from the end of January 2027. ErrorEngine can send through Microsoft Graph instead, with an application registered in Microsoft Entra ID. It needs no mailbox password, and SMTP can stay off.

In the Microsoft Entra admin center:

1. *App registrations* → *New registration*. Any name works, with accounts in this organizational directory only.
2. *API permissions* → *Add a permission* → *Microsoft Graph* → *Application permissions* → `Mail.Send`, then *Grant admin consent*.
3. *Certificates & secrets* → *New client secret*, and copy its value.

Then in `.env`:

```
M365_TENANT_ID=<Directory (tenant) ID, from the app's Overview>
M365_CLIENT_ID=<Application (client) ID>
M365_CLIENT_SECRET=<the secret's value>
MAIL_DEFAULT_SENDER=alerts@yourcompany.com
```

ErrorEngine now sends as `MAIL_DEFAULT_SENDER` and ignores the SMTP settings.

- `Mail.Send` lets the application send as any mailbox of the organization. Limit it to the sender in Exchange Online, with RBAC for Applications.
- The secret expires. Put a new one in `.env` before that day.
- Microsoft 365 accepts an email without saying that an address does not exist. The refusal comes back later as an email to `MAIL_DEFAULT_SENDER`, so look in that mailbox now and then.

### Long emails

An email lists the first 100 errors (`EMAIL_MAX_ROWS`). When there are more, it says how many and attaches all of them in a CSV file, unless the file would be larger than 2 MB. A value longer than 2,000 characters is cut in the email and whole in the file.

Where the comma is the decimal separator, as in Italy, Excel expects `;` between the values. Set `CSV_SEPARATOR=;` and the decimal numbers get their comma too. In the file, a text that a spreadsheet would run as a formula starts with a `'`.

To change how the emails look, see [Email templates](templates.md).

## Channels

Create a channel from **Notification channels** → **New channel**, then tick it in the query form.

| Type | What it needs |
|------|---------------|
| Webhook | A URL, POST or PUT, and optional headers as a JSON object |
| Telegram | The token of a bot and a chat ID. The form says where to find them |
| Teams | The URL of a Workflows webhook. In Teams open Workflows, choose the template "Send webhook alerts to a channel", then the team and the channel, and copy the URL |
| Slack | The URL of an Incoming Webhook. Create a Slack app, turn on Incoming Webhooks, choose **Add New Webhook to Workspace** and the channel, and copy the URL |

Telegram and Slack show the first 5 errors of a notification, Teams the first 3. A webhook gets up to 50.

### What a webhook receives

A webhook receives a JSON object:

| Field | Content |
|-------|---------|
| `event` | What happened, one of the events below |
| `timestamp` | When it was sent, in UTC: `2026-11-13T17:00:00Z` |
| `query` | `id`, `name` and `description` of the query |
| `errors_count` | How many errors there are |
| `errors` | The rows of the errors, up to 50 |
| `error_ids` | The id of each of those errors, in the same order |
| `title`, `message` | The text of an alert, in place of the errors |
| `url` | The page to open, if [`ERRORENGINE_URL`](#links-to-errorengine) is set |

| Event | Sent when |
|-------|-----------|
| `errors_detected` | There are new errors |
| `errors_reminder` | Errors already notified are still open |
| `monitor_failed` | A query cannot read its source |
| `monitor_late` | Some queries are due and are not being checked. The `id` of `query` is `null` |
| `monitor_recovered` | One of the two problems above is over |
| `monitor_undelivered` | An address or a channel is not getting the notifications |

An error keeps its id in reminders and in repeated deliveries, so the receiver can recognize it, and can [resolve it](api-reference.md). Answer as soon as the message arrives, and do the work afterwards: a webhook that takes longer than `HTTP_TIMEOUT_SECONDS` can receive the same message again.

Values have the same form from every database. Numbers are JSON numbers, or text when JSON would lose some of their digits. Dates are in ISO 8601 (`2026-11-27T10:00:00`). Everything else is text.

## Links to ErrorEngine

A notification can link to the active errors of its query, and an alert to the page of the query. To have the links, add to `.env` the address where users open ErrorEngine:

```
ERRORENGINE_URL=https://errors.example.com
```

Whoever follows a link has to sign in.

## When a notification cannot be delivered

ErrorEngine tries again only the addresses and channels that did not get it, after 1, 5, 15 and 60 minutes, then every hour. How long it goes on depends on the reason:

| Reason | What happens |
|--------|--------------|
| The mail server or the channel is down, or asks to try later | It goes on for as long as the error is open. The error shows **Delivery pending** |
| The email settings do not work, for example because the password is wrong | The same. **Send test email** in **Settings** says why |
| The mail server refuses an address, or a channel refuses the message | It stops after 5 attempts (`NOTIFY_ATTEMPTS`). The error shows **Not delivered**, to whom and why |
| The address of a channel no longer exists | It stops at once |

An error that is resolved in the meantime is not sent any more. With `NOTIFY_ATTEMPTS=1` there are no retries at all.

Some mail servers accept every address and send the refusal later, as an email to the sender. ErrorEngine does not see it.

## Alerts about ErrorEngine itself

ErrorEngine also tells you when something keeps it from doing its work:

- a query cannot read its source, after 3 failed checks in a row (`MONITOR_FAILURE_THRESHOLD`);
- a query has been due for more than 5 minutes and is not being checked, for example because the disk is full;
- an address or a channel is not getting the notifications.

The alerts go to `ERRORENGINE_ADMIN_EMAILS`, or to the recipients of the query if that setting is empty, and to the channels of the query. For the first two problems, a second message says when they are over.

ErrorEngine cannot tell you that it is not running: for that, see [External monitoring](configuration.md#external-monitoring).

## Planned work

**Pause notifications** on the Dashboard holds every notification, reminder and alert, for up to 3 days. The checks go on. When the pause ends, or with **Resume now**, the errors that are still open are sent within a minute. Those resolved during the pause are not.

Scripts can start and end a pause through the [API](api-reference.md).

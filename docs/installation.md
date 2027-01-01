# Installation

ErrorEngine is one process in one folder. It needs no database server, and nothing on the computers it reads. It runs on [Windows](#windows), on [Linux and macOS](#linux) with Python 3.11 to 3.15, or in [Docker](#docker).

Once it runs, you can [open it from other computers](#from-other-computers), [update it](#updating) and [back it up](#backup-and-restore).

## Windows

1. Install [Python](https://www.python.org/downloads/).
2. Download [ErrorEngine](https://github.com/mpescimoro/ErrorEngine/archive/refs/heads/stable.zip). Unpack it and move its folder to `C:\ErrorEngine`.
3. Open the folder and double-click `start.bat`. If Windows warns that the file comes from the Internet, choose to run it. The first time it installs what ErrorEngine needs, which takes a few minutes, and asks you to choose the password of the user `admin`.
4. Open http://127.0.0.1:5000 and sign in. Next, create [your first monitor](getting-started.md).

ErrorEngine runs for as long as its window is open. Press Ctrl+C in the window to stop it.

These guides give commands to run in the folder of ErrorEngine. To open a terminal there, right-click inside the folder and choose *Open in Terminal*.

### Start it with the computer

A scheduled task can start ErrorEngine with the computer, without a window and before anybody signs in. Close the window of ErrorEngine, open PowerShell as administrator and paste:

```powershell
$folder = 'C:\ErrorEngine'
$run = New-ScheduledTaskAction -Execute "$folder\venv\Scripts\python.exe" -Argument "`"$folder\serve.py`""
$when = New-ScheduledTaskTrigger -AtStartup
$how = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName ErrorEngine -Action $run -Trigger $when -Settings $how -User SYSTEM
icacls $folder /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
Start-ScheduledTask -TaskName ErrorEngine
```

The task runs as SYSTEM, which can do anything on the computer. For this reason `icacls` leaves the folder to SYSTEM and to the administrators, so that nobody else can change what the task runs. From now on, open PowerShell as administrator to run the commands of these guides, and open Notepad as administrator to change `.env`.

After a change in `.env`, stop the task and start it again:

```powershell
Stop-ScheduledTask -TaskName ErrorEngine
Start-ScheduledTask -TaskName ErrorEngine
```

To remove the task, run `Unregister-ScheduledTask -TaskName ErrorEngine`.

## Linux

These commands are for Debian and Ubuntu. To try ErrorEngine, run them in your home folder:

```bash
sudo apt install python3 python3-venv git
git clone --branch stable https://github.com/mpescimoro/ErrorEngine.git
bash ErrorEngine/start.sh
```

The first time it installs what ErrorEngine needs, which takes a few minutes, and asks you to choose the password of the user `admin`. Then open http://127.0.0.1:5000, sign in, and create [your first monitor](getting-started.md). Press Ctrl+C to stop it.

On macOS the steps are the same, with Python from [python.org](https://www.python.org/downloads/).

If your `python3` is older than 3.11, install a newer one beside it: `sudo apt install python3.11 python3.11-venv` on Ubuntu 22.04, or `sudo dnf install python3.12` on Red Hat 9. Then create the environment with it before you run `start.sh`, for example with `python3.11 -m venv ErrorEngine/venv`.

### Start it with the computer

These commands install ErrorEngine in `/opt/errorengine`, with an account of its own:

```bash
sudo apt install python3 python3-venv git
sudo git clone --branch stable https://github.com/mpescimoro/ErrorEngine.git /opt/errorengine
sudo useradd --system --home-dir /opt/errorengine errorengine
sudo chown -R errorengine: /opt/errorengine
sudo -H -u errorengine bash /opt/errorengine/start.sh --set-password
```

The last one installs what ErrorEngine needs, asks for the password and stops. Then create a systemd service:

```bash
sudo tee /etc/systemd/system/errorengine.service <<'END'
[Unit]
Description=ErrorEngine
Wants=network-online.target
After=network-online.target

[Service]
User=errorengine
ExecStart=/opt/errorengine/venv/bin/python /opt/errorengine/serve.py
Restart=on-failure
# The queries that are running finish first
TimeoutStopSec=90
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
END
sudo systemctl enable --now errorengine
```

After a change in `.env`, run `sudo systemctl restart errorengine`. To see the state of the service, run `systemctl status errorengine`.

If the server has no screen, reach it through SSH from your computer: run `ssh -L 5000:127.0.0.1:5000 name-of-the-server`, then open http://127.0.0.1:5000 in your browser.

## Docker

```bash
git clone --branch stable https://github.com/mpescimoro/ErrorEngine.git
cd ErrorEngine
docker compose run --rm errorengine --set-password
docker compose up -d
```

The third command builds the image, which takes a few minutes, and asks you to choose the password of the user `admin`. Then open http://127.0.0.1:5000 and sign in. From now on ErrorEngine starts together with Docker.

Your settings go in a file that you create next to `compose.yaml`, called `compose.override.yaml`. Start with your time zone, because the dates and the schedules are in UTC until you set it. You can add any other of the [settings](configuration.md#settings). If a value contains `$`, write `$$`.

```yaml
services:
  errorengine:
    environment:
      TIMEZONE: Europe/Rome
      MAIL_SERVER: smtp.example.com
```

`docker compose up -d` applies the changes, `docker compose logs -f` follows the log and `docker compose stop` stops ErrorEngine. The volume `data` keeps the database, its backups, the log, and `.env` with the password and the key.

### A database on the same computer

Inside a container, `localhost` is the container itself. In the connection, write `host.docker.internal` as the host: it is the computer that runs Docker.

On Linux, PostgreSQL and MySQL usually listen only on `127.0.0.1`, where a container cannot reach them. The simplest way is to install ErrorEngine [without Docker](#linux). To keep Docker, change the settings of the database:

1. Write `listen_addresses = '*'` in the settings of PostgreSQL, or `bind-address = *` in those of MySQL. Do not write the address of Docker instead: it may not exist yet when the computer starts, and MySQL would not start.
2. Let the networks of Docker sign in. PostgreSQL needs a line for `172.16.0.0/12` in `pg_hba.conf`, and MySQL a user such as `'reader'@'172.%'`.
3. Keep the other computers out: in the firewall, open the port of the database only to `172.16.0.0/12`.

To read a SQLite file, add its folder to `compose.override.yaml`:

```yaml
services:
  errorengine:
    volumes:
      - /srv/orders:/orders
```

The path to write in the connection is then `/orders/orders.db`. The container runs as the user 1000, which must be able to read the file.

## From other computers

By default only the computer that runs ErrorEngine can open it. The settings below go in `.env`, or in `compose.override.yaml` with Docker. Restart ErrorEngine after a change.

### With HTTPS

This is the recommended way. A reverse proxy on the same computer receives the browsers over HTTPS, and passes the requests to ErrorEngine. The simplest is [Caddy](https://caddyserver.com/docs/install), which also gets and renews the certificate. Write in its `Caddyfile`, with the name your users will open:

```
errors.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

A name that exists only on your network cannot have a public certificate. In this case add `tls certificate.pem key.pem` inside the braces, with a certificate of your company. You can also add `tls internal`: Caddy signs the certificate itself, and the browsers accept it once you install its root certificate on them.

Then tell ErrorEngine:

```
ERRORENGINE_HTTPS=true
ERRORENGINE_TRUSTED_PROXY=127.0.0.1
```

With `ERRORENGINE_HTTPS=true` users can sign in only from an `https://` address, or from the computer of ErrorEngine. `ERRORENGINE_TRUSTED_PROXY` is the address of the proxy: ErrorEngine lets only this address say where the users come from. With Docker write `"*"` instead, because the requests of the proxy arrive from an address of Docker, and nothing else can reach the port.

To check, sign in from another computer. The log must show `Login: admin from …` with the address of that computer, not of the proxy.

**nginx** needs three headers, which Caddy sends by itself:

```nginx
server {
    listen 443 ssl;
    server_name errors.example.com;
    ssl_certificate     /etc/ssl/errorengine/certificate.pem;
    ssl_certificate_key /etc/ssl/errorengine/key.pem;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

**IIS** and any other proxy work too, if they send the same three headers.

- If the proxy is on another computer, also set `ERRORENGINE_HOST=0.0.0.0`, write the address of the proxy in `ERRORENGINE_TRUSTED_PROXY`, and let only the proxy through the firewall.
- To make the browsers always use HTTPS (HSTS), add the header in the proxy. With nginx it is `add_header Strict-Transport-Security "max-age=31536000" always;`. It applies to every port of that name for a year, so use it only if nothing else on the name needs `http://`.
- The pages load only the files of ErrorEngine. A proxy that adds scripts, styles or a stricter Content-Security-Policy breaks them.

### Without HTTPS

Do this only on a network you trust. The password travels unencrypted, and the log says so at every start.

```
ERRORENGINE_HOST=0.0.0.0
```

Open the port in the firewall, then open `http://name-of-the-computer:5000` from the other computers. On Windows, in PowerShell as administrator:

```powershell
New-NetFirewallRule -DisplayName ErrorEngine -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow
```

On Ubuntu run `sudo ufw allow 5000/tcp`. On Red Hat run `sudo firewall-cmd --permanent --add-port=5000/tcp` and `sudo firewall-cmd --reload`.

With Docker, publish the port instead of setting `ERRORENGINE_HOST`:

```yaml
services:
  errorengine:
    ports: !override
      - "5000:5000"
```

## Updating

First read the entries of the [CHANGELOG](../CHANGELOG.md) that are newer than your version. Those with *Check before upgrading* say what to prepare. The update always has the same steps: stop ErrorEngine, replace its files, make a backup, which also installs what the new version needs, and start it again.

**Windows**, in PowerShell as administrator:

```powershell
Stop-ScheduledTask -TaskName ErrorEngine
cd C:\ErrorEngine
$zip = "$env:TEMP\ErrorEngine.zip"
Invoke-WebRequest https://github.com/mpescimoro/ErrorEngine/archive/refs/heads/stable.zip -OutFile $zip -UseBasicParsing
Expand-Archive $zip $env:TEMP -Force
Copy-Item $env:TEMP\ErrorEngine-stable\* . -Recurse -Force
.\start.bat --backup
Start-ScheduledTask -TaskName ErrorEngine
```

If you start ErrorEngine by hand, close its window instead of running the first line, and double-click `start.bat` instead of running the last one. If you got it with git, `git pull` replaces the four lines from `$zip` to `Copy-Item`.

**Linux**:

```bash
sudo systemctl stop errorengine
sudo -H -u errorengine git -C /opt/errorengine pull
sudo -H -u errorengine bash /opt/errorengine/start.sh --backup
sudo systemctl start errorengine
```

**Docker**, in the folder of ErrorEngine:

```bash
docker compose exec errorengine python serve.py --backup
git pull
docker compose up -d
```

An update does not touch `.env`, the database, `lib/jt400.jar`, your email templates, `requirements-override.txt` or `compose.override.yaml`.

The new version updates the database at its first start, and the log names each change (`Database updated: …`). If a change fails, the database stays as it was and ErrorEngine does not start.

To go back to your old version, restore the backup first and then put the old files back. The old version cannot read a database that the new one has changed.

### From a version before 2.6.1

If ErrorEngine stops and says that the database is of an older version, replace its files with those of [2.6.1](https://github.com/mpescimoro/ErrorEngine/archive/ef69ba3071044763977ed09e70d0613c0446c499.zip), start it once, and stop it. Then update as above.

## Backup and restore

| | Backup | Restore, with ErrorEngine stopped |
|---|---|---|
| **Windows** | `.\start.bat --backup` | `.\start.bat --restore FILE` |
| **Linux** | `bash start.sh --backup` | `bash start.sh --restore FILE` |
| **Docker** | `docker compose exec errorengine python serve.py --backup` | `docker compose run --rm errorengine --restore FILE` |

If ErrorEngine runs as a service on Linux, run the commands with its account: `sudo -H -u errorengine bash /opt/errorengine/start.sh --backup`.

The backup copies the database while ErrorEngine runs, checks the copy, and puts it in `instance/backups` with the date in its name. You can also give it a place: `--backup FOLDER` uses another folder, and `--backup FILE`, with a name that ends in `.db`, replaces the same file every time.

**Keep a copy of `.env` too, in another place.** The passwords in the backup are encrypted, and only the key in `.env` can read them. The rest of the backup is not encrypted, so protect it like the databases you read.

The restore checks the file, puts it in place of the database, and keeps the replaced database among the backups.

### Every night

On Windows, in PowerShell as administrator:

```powershell
$run = New-ScheduledTaskAction -Execute C:\ErrorEngine\venv\Scripts\python.exe -Argument 'C:\ErrorEngine\serve.py --backup D:\Backup'
Register-ScheduledTask -TaskName 'ErrorEngine backup' -Action $run -Trigger (New-ScheduledTaskTrigger -Daily -At 02:30) -User SYSTEM
```

`D:\Backup` must be a folder of the computer, because SYSTEM does not see the network drives of the users.

On Linux:

```bash
echo '30 2 * * * errorengine /opt/errorengine/venv/bin/python /opt/errorengine/serve.py --backup' | sudo tee /etc/cron.d/errorengine
```

With Docker, the command for cron is `docker compose -f /path/of/ErrorEngine/compose.yaml exec -T errorengine python serve.py --backup`.

Old backups stay until you delete them. This command adds a line to the same cron file, which deletes those older than 30 days:

```bash
echo '0 3 * * * errorengine find /opt/errorengine/instance/backups -name "*.db" -mtime +30 -delete' | sudo tee -a /etc/cron.d/errorengine
```

On Windows, run this now and then:

```powershell
Get-ChildItem D:\Backup\*.db | Where-Object LastWriteTime -lt (Get-Date).AddDays(-30) | Remove-Item
```

### With Docker

The backups and `.env` are in the volume `data`. These commands copy them out of it:

```bash
docker compose cp errorengine:/data/instance/backups ~/errorengine-backups
docker compose cp errorengine:/data/.env ~/errorengine-settings.env
```

For a restore, `FILE` is the path inside the container, such as `/data/instance/backups/errorengine-2026-12-28-023000.db`.

### On another computer

Install ErrorEngine there without starting it. Copy `.env` into its folder, together with `lib/jt400.jar`, your email templates and `requirements-override.txt` if you have them. Restore the backup, then start ErrorEngine. The queries, the open errors and the passwords are all there.

With Docker, take the two files out of the old volume as above, then run these commands in the new folder of ErrorEngine:

```bash
docker compose create
docker compose cp ~/errorengine-settings.env errorengine:/data/.env
docker compose cp ~/errorengine-backups/errorengine-2026-12-28-023000.db errorengine:/data/backup.db
docker compose run --rm --user root --entrypoint chown errorengine -R errorengine: /data
docker compose run --rm errorengine --restore /data/backup.db
docker compose up -d
```

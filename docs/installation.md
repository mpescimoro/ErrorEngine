# Installation

ErrorEngine is one process in one folder: no database server, no agents on the machines it reads. It runs on [Windows](#windows), on [Linux and macOS](#linux) with Python 3.11 to 3.15, or in [Docker](#docker).

Then: [open it from other computers](#from-other-computers), [update it](#updating), [back it up](#backup-and-restore).

## Windows

1. Install [Python](https://www.python.org/downloads/).
2. Download ErrorEngine from [GitHub](https://github.com/mpescimoro/ErrorEngine): *Code* → *Download ZIP*. Unpack it, and move its folder to `C:\ErrorEngine`.
3. Open the folder and double-click `start.bat`. If Windows warns that the file comes from the Internet, choose to run it. The first time it installs what ErrorEngine needs, which takes a few minutes, and asks you to choose the password of the user `admin`.
4. Open http://127.0.0.1:5000 and sign in. Next, [your first monitor](getting-started.md).

ErrorEngine works as long as its window is open; Ctrl+C in it stops ErrorEngine.

The commands in these pages go in a terminal opened in that folder: right-click in it, then *Open in Terminal*.

### Start it with the computer

A task of Windows starts ErrorEngine with the computer, without a window and with nobody signed in. Close the window of ErrorEngine, open PowerShell as administrator and paste:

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

The task runs as SYSTEM, which can do anything on the computer: `icacls` leaves the folder to SYSTEM and to the administrators, so that nobody else changes what it runs. From then on, open as administrator the PowerShell for the commands of these pages (`cd C:\ErrorEngine` first), and Notepad to change `.env`.

To stop it and start it again, as after a change in `.env`:

```powershell
Stop-ScheduledTask -TaskName ErrorEngine
Start-ScheduledTask -TaskName ErrorEngine
```

`Unregister-ScheduledTask -TaskName ErrorEngine` removes the task.

## Linux

The commands are for Debian and Ubuntu. To try ErrorEngine, from a folder of yours:

```bash
sudo apt install python3 python3-venv git
git clone https://github.com/mpescimoro/ErrorEngine.git
bash ErrorEngine/start.sh
```

The first time it installs what ErrorEngine needs, which takes a few minutes, and asks you to choose the password of the user `admin`. Open http://127.0.0.1:5000 and sign in; Ctrl+C stops it. Next, [your first monitor](getting-started.md).

macOS is the same, with Python from [python.org](https://www.python.org/downloads/). Where `python3` is older than 3.11, install a newer one beside it: `sudo apt install python3.11 python3.11-venv` on Ubuntu 22.04, `sudo dnf install python3.12` on Red Hat 9. Then, before `start.sh`, make the environment with that one: `python3.11 -m venv ErrorEngine/venv`.

### Start it with the computer

As a service of systemd, in `/opt/errorengine`, with an account of its own:

```bash
sudo apt install python3 python3-venv git
sudo git clone https://github.com/mpescimoro/ErrorEngine.git /opt/errorengine
sudo useradd --system --home-dir /opt/errorengine errorengine
sudo chown -R errorengine: /opt/errorengine
sudo -H -u errorengine bash /opt/errorengine/start.sh --set-password
```

The last line installs what ErrorEngine needs, asks for the password and stops. Then the service:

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

`sudo systemctl restart errorengine` restarts it, as after a change in `.env`; `systemctl status errorengine` says how it is.

On a server without a screen, open it from your computer through SSH: `ssh -L 5000:127.0.0.1:5000 name-of-the-server`, then http://127.0.0.1:5000 in your browser.

## Docker

```bash
git clone https://github.com/mpescimoro/ErrorEngine.git
cd ErrorEngine
docker compose run --rm errorengine --set-password
docker compose up -d
```

The third line builds the image, which takes a few minutes, and asks you to choose the password of the user `admin`. Then open http://127.0.0.1:5000 and sign in. ErrorEngine starts again with Docker.

Your settings go in a file that you create beside `compose.yaml`, `compose.override.yaml`: the time zone, then any other of [Configuration](configuration.md#settings). In a value, write `$` twice.

```yaml
services:
  errorengine:
    environment:
      TIMEZONE: Europe/Rome
      MAIL_SERVER: smtp.example.com
```

`docker compose up -d` applies a change, `docker compose logs -f` follows the log, `docker compose stop` stops ErrorEngine. What it keeps is in the volume `data`: the database, its backups, the log, and `.env` with the password and the key of the first start.

## From other computers

Only the computer it runs on reaches ErrorEngine, unless you say otherwise. In what follows the settings go in `.env`, or in `compose.override.yaml` with Docker; restart ErrorEngine after.

### With HTTPS

The way to prefer: a reverse proxy on the same computer answers the browsers with HTTPS, and passes the requests on to ErrorEngine. The simplest one is [Caddy](https://caddyserver.com/docs/install), which also gets and renews the certificate. In its `Caddyfile`, with the name you want to open:

```
errors.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

A name that only your network knows cannot have a public certificate: add the line `tls internal`, and Caddy signs one itself, which the browsers accept once its root certificate is installed on them; or `tls certificate.pem key.pem`, with one of your company.

In the settings of ErrorEngine:

```
ERRORENGINE_HTTPS=true
ERRORENGINE_TRUSTED_PROXY=127.0.0.1
```

With Docker `ERRORENGINE_TRUSTED_PROXY` is `"*"`: the proxy arrives from an address of Docker, and only this computer reaches the port.

Then sign in: in the log, `Login: admin from …` must show the address of your computer, not the one of the proxy.

**nginx** needs three headers, that Caddy sends by itself:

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

**IIS** and any other proxy work too, if they send the same three.

- With the proxy on another computer, set also `ERRORENGINE_HOST=0.0.0.0`, put the address of the proxy in `ERRORENGINE_TRUSTED_PROXY`, and let only the proxy through the firewall.
- To have the browsers use HTTPS only (HSTS), the proxy adds the header: with nginx `add_header Strict-Transport-Security "max-age=31536000" always;`. It covers the name on every port: add it only if nothing else on that name is opened with `http://`, or the browsers refuse it until `max-age` runs out. To go back, the proxy sends `max-age=0` for a while.
- ErrorEngine sends its own Content-Security-Policy, and its pages load only its files: a proxy that adds scripts or styles to the pages, or a stricter policy, breaks them.

### Without HTTPS

Only in a network you trust: the password and the session cross it in clear, and the log says so at every start.

```
ERRORENGINE_HOST=0.0.0.0
```

Then let the port through the firewall and open `http://name-of-the-computer:5000` from the others. On Windows, in PowerShell as administrator:

```powershell
New-NetFirewallRule -DisplayName ErrorEngine -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow
```

On Ubuntu `sudo ufw allow 5000/tcp`, on Red Hat `sudo firewall-cmd --permanent --add-port=5000/tcp` and `sudo firewall-cmd --reload`. With Docker, in the place of `ERRORENGINE_HOST`:

```yaml
services:
  errorengine:
    ports: !override
      - "5000:5000"
```

## Updating

First read the entries of the [CHANGELOG](../CHANGELOG.md) after your version: *Check before upgrading* says what to do before. The steps are the same everywhere: stop ErrorEngine, replace its files, make a backup, which also installs what the new version needs, start it again.

**Windows**, in PowerShell as administrator:

```powershell
Stop-ScheduledTask -TaskName ErrorEngine
cd C:\ErrorEngine
$zip = "$env:TEMP\ErrorEngine.zip"
Invoke-WebRequest https://github.com/mpescimoro/ErrorEngine/archive/refs/heads/main.zip -OutFile $zip -UseBasicParsing
Expand-Archive $zip $env:TEMP -Force
Copy-Item $env:TEMP\ErrorEngine-main\* . -Recurse -Force
.\start.bat --backup
Start-ScheduledTask -TaskName ErrorEngine
```

If you start ErrorEngine by hand, close its window in place of the first line, and double-click `start.bat` in place of the last one. If you got it with git, `git pull` does the four lines from `$zip` on.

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

`.env`, the database, `lib/jt400.jar`, the email templates you added, `requirements-override.txt` and `compose.override.yaml` stay as they are.

The first start of the new version brings the database up to date, and the log names each change (`Database updated: …`). If one fails, the database stays as it was, ErrorEngine does not start and the log says which. To go back to the version you had, restore the backup first and then put its files back: that version does not know what the new one changed.

## Backup and restore

| | Backup | Restore, with ErrorEngine stopped |
|---|---|---|
| **Windows** | `.\start.bat --backup` | `.\start.bat --restore FILE` |
| **Linux** | `bash start.sh --backup` | `bash start.sh --restore FILE` |
| **Docker** | `docker compose exec errorengine python serve.py --backup` | `docker compose run --rm errorengine --restore FILE` |

The backup copies the database while ErrorEngine runs, checks the copy and puts it in `instance/backups`, with the date in its name. `--backup FOLDER` puts it there instead; `--backup FILE`, with a name that ends in `.db`, replaces that file each time, which is right where another program already keeps the history of the folder. Where ErrorEngine is a service of Linux, the commands run with its account: `sudo -H -u errorengine bash /opt/errorengine/start.sh --backup`.

**Keep `.env` too, in another place**, readable only by who manages ErrorEngine: the passwords in the backup are encrypted, and its `ERRORENGINE_ENCRYPTION_KEY` is what reads them. With Docker, both come out of the volume with:

```bash
docker compose cp errorengine:/data/instance/backups ~/errorengine-backups
docker compose cp errorengine:/data/.env ~/errorengine-settings.env
```

The restore checks the file, puts it in place of the database and keeps the database of before among the backups. With Docker FILE is inside the container, as `/data/instance/backups/errorengine-2026-12-28-023000.db`.

### Every night

The copies do not delete each other: remove the old ones now and then, or give a file name.

On Windows, in PowerShell as administrator:

```powershell
$run = New-ScheduledTaskAction -Execute C:\ErrorEngine\venv\Scripts\python.exe -Argument 'C:\ErrorEngine\serve.py --backup D:\Backup'
Register-ScheduledTask -TaskName 'ErrorEngine backup' -Action $run -Trigger (New-ScheduledTaskTrigger -Daily -At 02:30) -User SYSTEM
```

`D:\Backup` is a folder of the computer itself: SYSTEM does not see the network drives of the users.

On Linux:

```bash
echo '30 2 * * * errorengine /opt/errorengine/venv/bin/python /opt/errorengine/serve.py --backup' | sudo tee /etc/cron.d/errorengine
```

With Docker the command for cron is `docker compose -f /path/of/ErrorEngine/compose.yaml exec -T errorengine python serve.py --backup`.

### On another computer

Install ErrorEngine there without starting it. Copy `.env` into its folder, and `lib/jt400.jar`, your email templates and `requirements-override.txt` if you have them; restore the backup, then start it. It finds everything: the queries, the open errors, the passwords.

With Docker, from the new folder of ErrorEngine, with the two files taken out of the old volume as above:

```bash
docker compose create
docker compose cp ~/errorengine-settings.env errorengine:/data/.env
docker compose cp ~/errorengine-backups/errorengine-2026-12-28-023000.db errorengine:/data/backup.db
docker compose run --rm --user root --entrypoint chown errorengine -R errorengine: /data
docker compose run --rm errorengine --restore /data/backup.db
docker compose up -d
```

# Deploying poolhound

Two machines, two commands. Each script asks a few questions, checks what it
can and prints the next step. Running either one again later updates the
install and keeps your answers.

| | The server | The Pi |
|---|---|---|
| What it does | serves the pages, runs the collectors, holds the history | reads the pool panel, pushes readings out to the server |
| Command | `sudo ./deploy/install.sh` | `sudo ./deploy/install-pi.sh` |
| Asks for | hostname, email, time zone, a sign-in password | the server's address, the agent token, the time zone |

## Before you start

**The server.** Any Linux machine you can reach from the internet: a small VM
(1 vCPU, 1 GB RAM) or a box at home with ports forwarded.

- [ ] Ports **80 and 443** reach it from the internet. Let's Encrypt checks
  port 80 before it issues the certificate.
- [ ] A **DNS name** (for example `pool.example.com`) points at its public
  address.
- [ ] **git** is installed. Docker is optional, because the installer offers
  to install it.

**The Pi.** Any Raspberry Pi on the house network, next to the panel.

- [ ] **Raspberry Pi OS bookworm or later**, or Debian with Python 3.11 or
  newer.
- [ ] **AqualinkD** is installed and wired to the panel's RS485 pair, and
  `curl http://127.0.0.1:8000/api/devices` lists your circuits. That is the
  hard part. [README, steps 1 to 3](README.md#1-the-panel-and-the-rs485-pair)
  covers the wiring and the five settings that matter.
- [ ] The Pi can reach the server over HTTPS. Nothing needs to reach the Pi.

No Pi or panel? The server still gives you the chemistry, dosing and volume
tools and the lab collectors. Skip the Pi section.

## 1. The server

```bash
git clone https://github.com/jchirayath/poolhound && cd poolhound
sudo ./deploy/install.sh
```

It asks for four things:

- your hostname;
- an email for certificate warnings;
- the pool's time zone;
- a sign-in password. Press Enter to have one generated; it is shown once.

Then it writes `deploy/.env`, builds and starts the stack, installs the
collectors' cron schedule and waits until the site answers on https. Sign in
as `owner` with that password.

It also generates the **agent token**, the shared secret the Pi presents.
Keep the terminal open: the last lines show how to read the token for step 2.

## 2. The Pi

On the Pi:

```bash
git clone https://github.com/jchirayath/poolhound && cd poolhound
sudo ./deploy/install-pi.sh
```

It asks for:

- the server's address;
- the agent token. On the server, `sudo cat deploy/agent.token` prints it;
  paste it in, and nothing is shown as you type;
- the pool's time zone.

It checks that AqualinkD answers, creates a `poolhound` system user, writes
`/etc/poolhound/` and installs and starts the agent. Within a minute or two
the server's Control tab shows the panel.

## 3. After the install, in the Settings tab

None of these is required.

- **Lab results:** add a WaterGuru and/or Leslie's login under **Logins**.
  The collectors pick them up on their next run.
- **Alerts by email:** add the mail relay's login under **Logins**, then set
  the relay and who is notified under **Notifications**.
- **More people:** run `sudo ./deploy/install.sh --add-user NAME` on the
  server. Run it again with the same name to change that person's password.
  By default everyone who signs in is an admin; `[access]` in the config
  narrows that ([README, Sign-in](README.md#6-sign-in)).

## Updating

```bash
git pull && sudo ./deploy/install.sh        # on the server
git pull && sudo ./deploy/install-pi.sh     # on the Pi
```

Both keep your settings. Add `--reconfigure` to either to be asked again.

## Is it working?

Each check below says what success looks like.

- `https://<your host>/` loads, and the address bar shows a padlock.
- On the server, `sudo tail -n 20 /var/log/poolhound-cron.log` shows the
  collectors' output since the schedule started. The Collection tab, once
  you are signed in, grades each collector as working, late or broken.
- On the Pi, `journalctl -u poolhound-agent -n 20` shows samples being pushed
  rather than "stream lost".
- On the Pi, `sudo PI_HOST=local ./deploy/update-pi.sh --check` grades the
  agent: its revision, its token and whether AqualinkD answers.

## When something goes wrong

| What you see | What it usually is |
|---|---|
| The browser warns about the certificate, or the installer says "did not answer on https" | DNS does not point at this server yet, or port 80 is closed. Caddy keeps retrying, so fix it and wait a minute. |
| "something else is listening on port 80" | Another web server is on the host. poolhound's own Caddy needs both ports, so stop that server. (Merging poolhound into a stack you already run is what the Azure deployment does; see [deploy/README.md](deploy/README.md#the-azure-deployment).) |
| The Pi says the server "did not answer /api/health" | A typo in the address, or the server is not up yet. Check it in a browser from the Pi's network. |
| The agent log says `401` | The token on the Pi does not match the server's. Run `sudo ./deploy/install-pi.sh --reconfigure` and paste it again. |
| The agent log says it cannot reach AqualinkD | AqualinkD is not running or not on port 8000. Check `curl http://127.0.0.1:8000/api/devices` on the Pi. |
| The pages load but nothing new arrives | The cron schedule is missing. Run `sudo ./deploy/install-cron.sh`. |

## Backups and restore

Every night at 02:40 UTC the server writes a dated tarball of the whole
history to `/var/lib/poolhound/backups`. That copy is on the same machine, so
copy it somewhere else as well: `rsync` from another machine, or set
`POOLHOUND_BACKUP_OFFBOX` in `deploy/.env` to a mount that is not this
server's disk.

To restore onto a fresh server:

1. Install it as above.
2. Stop the stack: `docker compose -f deploy/compose.yml stop`.
3. Unpack the tarball into the data volume:
   `docker compose -f deploy/compose.yml run --rm --no-deps -v /path/to/backup.tgz:/b.tgz:ro --entrypoint tar poolhound xzf /b.tgz -C /data`.
4. Start the stack: `docker compose -f deploy/compose.yml up -d`.

The history is what cannot be re-measured. Everything else can be rebuilt by
running the installer again.

## Going further

- [README.md](README.md) explains how it is built and why.
- [deploy/README.md](deploy/README.md) is the full runbook, including running
  behind a proxy you already have.
- [docs/AGENT-PROTOCOL.md](docs/AGENT-PROTOCOL.md) covers rotating the agent
  token.
- The **author's own deployment** is different: an Azure VM with Key Vault and
  an Azure Files share. It uses `deploy/bootstrap-server.sh` instead of
  `install.sh`. You do not need it; [deploy/README.md](deploy/README.md#the-azure-deployment)
  describes it for anyone who wants the same.

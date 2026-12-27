# the server

> **Deploying your own?** Start at **[DEPLOY.md](../DEPLOY.md)**: one
> command on the server (`sudo ./deploy/install.sh`), one on the Pi
> (`sudo ./deploy/install-pi.sh`). [Running it anywhere](#running-it-anywhere-the-short-version)
> below says what the server's installer sets up. Most of the rest of this
> file is the runbook for **the author's own deployment**: an Azure VM with
> Key Vault and an Azure Files share, merged into a stack that runs other
> services. [The Azure deployment](#the-azure-deployment) is how to stand up
> the same.

poolhound's system of record since 2026-09-12. Before that it ran on a
workstation; the history from that period is in the same CSVs and nothing was
lost in the move.

## The shape of it

```
                    the internet
                         │
              ┌──────────┴──────────┐
              │  Caddy (the server)      │  TLS, and the only thing that decides
              │  poolhound.example.com │  who may do what
              │  pool.example.com      │
              └──────────┬──────────┘
        public ──────────┼────────── Entra ID (oauth2-proxy)
        stats, chemistry │ control, chemicals, settings, every write
        calculator, help │
              ┌──────────┴──────────┐
              │  poolhound          │  python:3.12-slim, expose 8787,
              │  (docker)           │  NEVER published
              └────┬──────────┬─────┘
                   │          │
       /mnt/poolhound   Key Vault   poolhound_vault   /api/agent/* ← bearer
       Azure Files      the vault   a local docker      token, no Entra
       the CSVs         passwords   volume, /vault            ↑
                                          ┌──────────┴──────────┐
                                          │  the Pi             │
                                          │  poolhound-agent    │  connects OUT.
                                          │  → AqualinkD        │  Nothing dials in.
                                          └─────────────────────┘
```

Three classes of request, and they must not be confused:

- **public** — the stats, the chemistry reference, the volume calculator. No
  sign-in by design: they are the useful, harmless part.
- **private** — control, the dose log, settings, every write. Entra ID.
- **agent** — `/api/agent/*`, bearer token at the application, and it **must**
  bypass Entra: oauth2-proxy answers a machine with an HTML sign-in page, which
  an agent cannot satisfy and would retry for ever.

`/api/health` is the awkward one: both builds call it, so it can be neither.
It asks oauth2-proxy, passes the identity through when there is a session, and
on 401 proxies the request anyway, anonymously.

## Why the valuable things are not on the server

The CSVs are on an Azure Files share and the passwords in Key Vault, read
through the VM's managed identity. The server holds neither, so it can be rebuilt,
replaced or moved without losing a reading or re-typing a password.

The services are `waterguru`, `leslies`, `smtp` and `ai` — the last being the
key for the Ask AI tab, which is a credential like any other and goes the same
way. Its endpoint and model are ordinary settings in `config.toml`; only the
key is a secret. An install that never configures it has an Ask AI tab that
says so and sends nothing.

One qualification, added when the credential store was given a durable home.
Key Vault answers for the services named `poolhound-<service>-user` and
`-password`. Anything else — SMTP is the realistic case — falls back to the
encrypted vault, and that now lives in a docker volume (`poolhound_vault`,
mounted `/vault`, mode 0700) rather than in the container layer, where a
`--force-recreate` was deleting it while Settings reported the credential as
stored. A container rebuild keeps it; a VM rebuild does not, so anything you
care about surviving the server entirely belongs in Key Vault. `vault.put()` now
refuses when Key Vault holds the secret OR when it cannot be reached, rather
than writing a local copy that the vault would shadow.

Deliberately not on the share: it is mounted `file_mode=0660`, which is the
wrong permissions for a secret.

`config.toml` lives on the share, at `/mnt/poolhound/config.toml`. That is the
only durable place for it — `save_settings` refuses to write anywhere else when
`POOLHOUND_DATA` is set, because a config inside the container is a setting that
reports success and is gone by morning. `bootstrap-server.sh` seeds it from
`config.example.toml` if the share has none.

Key Vault rather than an encrypted file because the file needs a key, and on a
server that key has to sit on the same disk as the thing it protects. That is a
lock with the key taped to the door. A managed identity has no key at all.

## The Azure deployment

`bootstrap-server.sh` runs on a workstation with the Azure CLI (`az`), signed
in to the subscription, and reaches the VM through `az ssh`. It needs:

- **`deploy/.env`** (`server.env` is still read, for older checkouts),
  holding the Azure names from `server.env.example`: `RG`, `VM`,
  `SERVER_IP`, `STACK`, `STORAGE`, `SHARE`, `VAULT`, plus `PUBLIC_HOSTS`,
  `OAUTH2_HOST`, `SERVER_NAME` and `COMPOSE_PROJECT`. None of these is a
  secret.
- **The stack's own `.env` on the VM**, which the host's compose file
  interpolates. It holds `POOLHOUND_KEYVAULT` (the vault's name),
  `POOLHOUND_PUBLIC_HOSTS`, `POOLHOUND_OAUTH2_HOST`,
  `POOLHOUND_PROXY_SECRET` (`openssl rand -hex 32`) and, optionally,
  `POOLHOUND_BACKUP_OFFBOX`. The deploy prints the lines it is missing.
- **The secrets in Key Vault**, read by the VM's managed identity, which the
  script grants `Key Vault Secrets User`:

| Secret name | What it holds |
|---|---|
| `poolhound-agent-token` | the token the Pi presents; the same value goes in the Pi's `/etc/poolhound/agent.token` |
| `poolhound-agent-token-previous` | only during a rotation: `<old token> <YYYY-MM-DDTHH:MM:SSZ>` ([AGENT-PROTOCOL](../docs/AGENT-PROTOCOL.md)) |
| `poolhound-waterguru-user`, `poolhound-waterguru-password` | the WaterGuru login |
| `poolhound-leslies-user`, `poolhound-leslies-password` | the Leslie's login |
| `poolhound-smtp-user`, `poolhound-smtp-password` | the mail relay, if it needs one |
| `poolhound-ai-user`, `poolhound-ai-password` | the provider's name and the API key for Ask AI |
| `poolhound-heartbeat-user`, `poolhound-heartbeat-password` | the monitor's name and the push URL `bin/watch` pings |
| `poolhound-pod-read-token` | optional: a read-only token for `GET /api/agent/pod` |

The names come from `vault.kv_names()`, `vault.TOKEN_SECRET`,
`vault.TOKEN_SECRET_PREVIOUS` and `vault.POD_READ_SECRET`. Set each one
without putting the value on a command line, where the process list would
show it:

```bash
read -rs v && printf %s "$v" | az keyvault secret set --vault-name "$VAULT" \
  -n poolhound-agent-token --file /dev/stdin -o none; unset v
```

A service with nothing in Key Vault falls back to the encrypted vault in the
`poolhound_vault` volume, which the Settings tab writes.

## Putting it back

```bash
az login
./deploy/bootstrap-server.sh            # provision, deploy, verify
./deploy/bootstrap-server.sh --check    # verify only, change nothing
```

It creates the resource group's share and vault if they are missing, but
**empty**, and says so.

It recreates the mount, the container, the vhost, the cron and the image. It
does **not** recreate the CSVs, the config, the passwords or the agent token —
and that is the design, not a gap. A script that could recreate the secrets
would be a script that contains them.

If the share is empty it says so and refuses to call the run a success.

**`--check` answers "is it current" as well as "is it working".** It used to
compare the image's REVISION only with the pages that image rendered, and an
old image agrees with its own pages perfectly: on 2026-09-28 the server was
three commits behind after four days of failed builds, with every line green.
It now hands the same REVISION to `deploy/rev-freshness.sh`, which fetches
`origin main` (read-only: it moves `origin/main` in this clone and nothing
else) and grades it:

| the deployed revision is | against `origin/main` | against local `main` |
|---|---|---|
| the tip | ✓ | ✓ |
| behind | **fails**, naming N and listing the missing subjects (ten, then "… and K more not shown") | **fails** — merged here, not shipped |
| ahead | warns UNPUSHED — the server runs what origin has never seen | warns — this checkout needs a pull |
| on neither (an unmerged branch) | **fails**, NOT ON MAIN, listing what only the server has | **fails** |
| `-dirty` | **fails**, separately: code no commit records | |
| unrecognised, or a hash this clone lacks | **fails** — cannot tell | |

A fetch that fails is a failure too; the comparison then runs against the
`origin/main` last fetched and says so. Local `main` ahead of `origin/main` is
always a warning, "PUSH HAS DRIFTED", whatever is deployed. `update-pi.sh
--check` runs the same comparison for the Pi's REVISION.

## Operating it

```bash
az ssh config --file ~/.ssh/poolhound/ssh.config -g "$RG" -n "$VM" --overwrite
ssh -F ~/.ssh/poolhound/ssh.config "$SERVER_IP"

sudo docker compose -f $STACK/compose.yml logs poolhound --tail 50
sudo grep poolhound /var/log/syslog | tail          # did cron fire
sudo $STACK/poolhound/collect.sh render
```

The Entra SSH certificate is short-lived — re-run `az ssh config` when it
expires, which is roughly hourly.

On the Pi — from a machine on the house LAN, which is the only place that can
see both it and the server. `PI_USER` and `PI_KEY` default to the current user and
`~/.ssh/id_ed25519`; set them if that is not the login.

**Two things bite here every time.** `PI_KEY`'s default is very likely not the
key that authorises you on the Pi, so `--check` fails at the SSH step before it
has told you anything. And if `site.pi_host` is an mDNS `.local` name, **ssh on
macOS will not resolve it even though `ping` and `dscacheutil` both do** — so it
reports the host as unknown while the Pi is sitting there answering. Set
`PI_HOST` to the address, or give the Pi a `Host` entry in `~/.ssh/config`:

```bash
PI_HOST=<address> PI_KEY=~/.ssh/<key> ./deploy/update-pi.sh --check
```

```bash
./deploy/update-pi.sh --check     # revision, service state, pump telemetry
./deploy/update-pi.sh             # ship it and restart

systemctl status poolhound-agent  # on the Pi itself
journalctl -u poolhound-agent -n 50
```

**After any change to the unit's sandbox, watch the watchdog timestamp actually
move.** This is the one property neither a unit file nor `bin/selftest` can
establish, because it only advances when systemd has received a datagram:

```bash
systemctl show poolhound-agent -p WatchdogTimestamp -p NRestarts -p MainPID
sleep 60 && systemctl show poolhound-agent -p WatchdogTimestamp -p NRestarts
```

The timestamp should advance about every 30 s (`agent.WATCHDOG_PING_S`) against
the 120 s deadline, with `NRestarts` and `MainPID` unchanged. `WatchdogSec`
shipped once with `RestrictAddressFamilies=AF_INET AF_INET6` and no `AF_UNIX`:
`socket()` raised `EAFNOSUPPORT`, the agent's non-fatal notify handler swallowed
it exactly as designed, not one ping was ever sent, and systemd killed a
perfectly healthy agent every two minutes — while the journal showed only the
agent cheerfully logging that it was *about* to ping. If `NRestarts` is climbing
by one every two minutes, that is this.

Restarts during a real server outage land about twelve minutes apart
(`LINK_STALE_S` 600 plus `WatchdogSec` 120) against `StartLimitBurst=20` per
300 s, so a long outage cannot rate-limit the unit into a dead state.

```bash
systemctl status poolhound-agent-ensure.timer   # the healer is enabled
systemctl list-timers poolhound-agent-ensure.timer
journalctl -u poolhound-agent-ensure --since -1d   # silent unless it ACTED
```

A quiet healer is the healthy state: it logs one line at warning level when it
had to start the agent, and nothing at all otherwise.

**The unit's `MemoryMax=128M` is not enforced on a stock Raspberry Pi.** The
firmware boots with `cgroup_disable=memory`; systemd accepts the line, and
`MemoryCurrent` reads `[not set]`. Turning the controller on is one edit and
a reboot, and it is the same switch that makes a Docker `mem_limit` on that
board real — a Home Assistant container capped in its compose file was
uncapped for exactly this reason until the controller was on:

```bash
sudo cp -a /boot/firmware/cmdline.txt /boot/firmware/cmdline.txt.bak
sudo sed -i '1 s/$/ cgroup_memory=1 cgroup_enable=memory/' /boot/firmware/cmdline.txt
sudo reboot
# afterwards
cat /sys/fs/cgroup/cgroup.controllers              # now lists memory
systemctl show poolhound-agent -p MemoryCurrent -p MemoryMax
```

`cmdline.txt` must stay ONE line. A container created before the switch keeps
the limit it was created with — none — through a reboot; recreate it
(`docker compose up -d --force-recreate <service>`) and check
`docker inspect -f '{{.HostConfig.Memory}}'` is no longer 0. After any reboot
the agent usually starts before AqualinkD answers and logs `watch recovered
after N failed attempt(s)` within a minute: expected, and it heals itself.

`--check` compares the Pi's `REVISION` against the local git rev and exits
non-zero on a mismatch — and then against `origin/main` and local `main`
through `rev-freshness.sh`, because a Pi deployed from a feature branch or an
unpulled clone matched the checkout it was deployed from and read current. It used to print `agent.py`'s mtime, which `rsync -a`
copies from the source checkout — so it reported when the repo was cloned, not
what was deployed, and could not detect the three-week drift this script exists
to prevent. The first run after that was fixed found the agent 34 commits
behind.

AqualinkD on the Pi listens on **0.0.0.0:8000 with no authentication of any
kind**. Anything on the house LAN can drive the pool. That is why the server has no
route to it and the agent connects outward instead.

## Run every tool through `collect.sh`, never from a shell on the server

```bash
sudo $STACK/poolhound/collect.sh render     # yes
cd ~/poolhound && bin/chem acid 16 floz                      # NO
```

Not a style preference. `locking.exclusive()` keys its lock directory on the
absolute path of the data directory, and the two namespaces disagree about what
that path is: inside the container it is `/data`, on the host it is
`/mnt/poolhound`. They hash differently, and the lock files are in the
`poolhound_locks` tmpfs volume at `/run/poolhound` inside the containers rather than anywhere on the host anyway — so a writer started from a
host shell takes a lock **nobody else is looking at** and appends to the share
with no mutual exclusion and no warning. A render holds that lock for about half
a second every six hours, and a cron collector holds it too; that is the window
a host-side `bin/chem` would land in.

`collect.sh` runs its argument with `docker compose run --rm poolhound-jobs`:
the same image, the same `/data` path and the same `poolhound_locks` volume as
the server, so every writer takes the same locks, and a memory limit of its own
(384 MB), so a job never spends the server's 512 MB or the photo decode's room
inside it. The same applies to anything else that writes: `bin/chem`,
`bin/wg-collect`, `bin/leslies`, `bin/render`.

`collect.sh` also takes a per-tool `flock -n` in `/run/poolhound`, so a tick
that finds the previous run still going records an ordinary **skip** (exit 0)
instead of stacking a second copy, and every run is bounded by `timeout`
*inside* the container (5 min for the pulls, 10 for watch and render, 30 for
backup) — killing the docker client on the host would leave the exec'd process
running. Its status record on the share is written as uid 1010 through a temp
file and a rename, never as root: the container can write the share, and a
root `printf >` would follow a symlink it planted.

**The share is mounted without `mfsymlinks`.** Nothing needs links on it, and
with the option the container could create one. A host whose fstab predates
this keeps the option until the line is edited — `--check` fails until then:

```bash
sudo sed -i '\|/mnt/poolhound|s/,mfsymlinks//' /etc/fstab
cd $STACK && sudo docker compose stop poolhound \
  && sudo umount /mnt/poolhound && sudo mount /mnt/poolhound \
  && sudo docker compose up -d poolhound
```

**The deploy ships what git tracks, and nothing else.** `bootstrap-server.sh`
stages `git ls-files` in a private temp directory and rsyncs that, and refuses
to run with an untracked file under `poolhound/` or `bin/` — a module no commit
holds is code REVISION cannot name. `deploy/server.env` is not shipped; nothing
on the server reads it. **The host's `compose.yml` is never rewritten in
place**: the merge keeps `compose.yml.<timestamp>.bak`, asks
`docker compose config -q` about the candidate, and only then renames it in;
volumes are matched on their container path, so a moved host path for `/data`
is kept rather than joined by a second mount.

## Files here

| | |
|---|---|
| `install.sh` | **the installer for your own server**: run with sudo on the server. It asks for the hostname, an email, the time zone and a password, then writes `.env`, `caddy/users.caddy` and `agent.token`, starts `compose.yml`, runs `install-cron.sh` and waits for https. Run it again to update. `--reconfigure` asks again; `--add-user NAME` adds someone who may sign in |
| `install-pi.sh` | **the installer for the Pi**: run with sudo on the Pi. It asks for the server's address, the agent token and the time zone, creates the `poolhound` user and `/etc/poolhound`, then runs `update-pi.sh` with `PI_HOST=local` |
| `agent.token` | written by `install.sh`; gitignored. The token the Pi presents, 0600 and owned by the containers' user (1010), mounted as a compose secret |
| `bootstrap-server.sh` | the author's Azure deployment: provision and verify the VM, the share, the vault, the image, the vhost and the cron. Not needed for `install.sh` |
| `Dockerfile` | python:3.12-slim; slim not alpine because `cryptography` has no musl wheel |
| `requirements.in` | what the image installs on purpose, and why; the source the lock is generated from |
| `requirements.txt` | the LOCK: every package, transitives included, each with its sha256; the Dockerfile installs it with `--require-hashes`. Generated from `requirements.in` by the command at its top, never edited by hand |
| `osv-scanner.toml` | the advisories the dependency scan accepts, each with its reason and an `ignoreUntil` date; read from beside `requirements.txt` by the deploy gate and the scheduled scan alike. An entry with no end date is a scan switched off |
| `Dockerfile.gate` | the browser gate's image: the server image's base and first layer, the Playwright client and Chromium's headless shell. The deploy builds it on the server and runs `bin/render` and `bin/drive` in it before the new container replaces the old one |
| `requirements-gate.in` | the gate image's installs: `requirements.in` at the lock's versions, plus the Playwright client |
| `requirements-gate.txt` | the gate's LOCK, generated from `requirements-gate.in` the same way |
| `compose.poolhound.yml` | the service, merged into the server's compose.yml |
| `compose.yml` | **the whole stack** — Caddy and poolhound, for a server running nothing else. This is the one to use |
| `compose.tunnel.yml` | the **no open ports** overlay, added by `install.sh` only when `.env` holds a `TUNNEL_TOKEN`: `cloudflared` dials out to Cloudflare, Caddy publishes nothing and serves `http://` to cloudflared alone, on a network the two share and poolhound is not on. Same vhost, same auth snippet |
| `poolhound.caddy` | the site: what is public, what is behind the sign-in, and why it is one `route` block. Addresses come from `{$POOLHOUND_PUBLIC_HOSTS}` |
| `caddy` | `Caddyfile` (the wrapper that imports the rest) and the two auth snippets — `auth-password.caddy` and `auth-forward.caddy`. Tunnel mode only: `Caddyfile.tunnel` (the same, plus trusting the pinned tunnel subnet's `CF-Connecting-IP`) and `edge-tunnel.caddyfile` (spliced into the top of the vhost's route: plain http is sent to https before any sign-in) |
| `poolhound-cron` | the collectors; the sampler is NOT here, it is on the Pi |
| `install-cron.sh` | the STANDALONE stack's schedule: run with sudo on the server, from the checkout, it installs `poolhound-cron` for that checkout in `/etc/cron.d`, the log's rotation, and the backup directory owned by uid 1010. `--check` compares, `--print` shows. The Azure deployment installs its own and this refuses to replace it |
| `poolhound-logrotate` | keeps the collectors' logs from filling the server's disk |
| `collect.sh` | runs one collector inside the running container |
| `kuma-heartbeat.py` | creates the Uptime Kuma PUSH monitor that watches `bin/watch`. Nothing inside poolhound can report its own absence, and an HTTP monitor would not have caught the forty-hour outage either — the site was up the whole time; what was dead was the thing that asks questions |
| `poolhound-agent.service` | the Pi unit. `update-pi.sh` installs it; it is NOT ordered after `aqualinkd.service`, which is `WantedBy=multi-user.target` *and* `After=multi-user.target` and so drags anything behind it into an ordering cycle. It carries `WatchdogSec=120` with `NotifyAccess=main`, and `RestrictAddressFamilies` **must** keep `AF_UNIX` — the ping is an AF_UNIX datagram, and without it systemd kills a healthy agent every two minutes |
| `poolhound-agent-ensure.service` | the healer: one shot, starts the agent if it is not running, and says so at warning level only when it had to |
| `poolhound-agent-ensure.timer` | runs the healer 2 min after boot and every 5 min. Covers what `Restart=always` cannot — a start job systemd deleted, or a service stopped by hand and forgotten. **To stop the agent deliberately, stop this timer too** (`systemctl stop poolhound-agent-ensure.timer poolhound-agent`) or `systemctl mask poolhound-agent`; otherwise it comes back within 5 min |
| `update-pi.sh` | ships the agent to the Pi, and `--check` compares its REVISION. Before each deploy it tars the current install into `/var/backups/poolhound` on the Pi (root-only, 0700, newest three kept; one small write to the card per deploy) — restore with `sudo tar xzf /var/backups/poolhound/poolhound-pre-<stamp>.tgz -C /opt` |
| `rev-freshness.sh` | the one comparison both `--check`s use for "is it CURRENT": a deployed REVISION against `origin/main` (fetched) and local `main`. Behind, not on main, dirty, or unanswerable fails; unpushed only warns. Validates the REVISION before git sees it, because it was read off another machine |
| `poolhound-local.html` | **poolhound local**: a copy of the optional page on the author's Pi — friendly circuit names, verified switching, and the agent's activity list — with the hostname removed. Nothing installs it; it is a reference, and `bin/screenshots` photographs it against a synthetic AqualinkD. See "Naming the door a panel change came through" |
| `pull-backup.sh` | run on a WORKSTATION: brings the newest server tarball off the VM, verifies it opens, holds `samples.csv` and that it is no shorter than the last copy's, keeps the newest 30 plus one a month for a year (by count, never by mtime). Read-only on the server, and it writes no CSV anywhere — it is not a collector, which is the distinction `refuse_off_deployment()` is about. `--check` grades what is already local and exits non-zero when it has gone stale. With `POOLHOUND_PULL_FROM=poolhound-backup@HOST` (and optionally `POOLHOUND_PULL_KEY`) it pulls over plain ssh from a server installed with `install.sh` instead, from any Linux or Mac; there a copy with no `samples.csv` (no Pi) must hold at least one history file and none of the append-only ones may shrink, while a pool whose last copy held `samples.csv` keeps the strict rule. `--print-schedule` / `--install-schedule` give that mode a daily crontab line or LaunchAgent (`com.poolhound.backup-pull-ssh`, never the Azure one's label) |
| `backup-serve.sh` | the ONLY command the off-site backup key can run. `install.sh --add-backup-key 'ssh-ed25519 …'` installs it root-owned as `/usr/local/libexec/poolhound-backup-serve`, creates the `poolhound-backup` system user in gid 1010 (which owns the backup directory), and pins the key to it with `command="…",restrict` in a root-owned `authorized_keys`. It answers `list`, `get NAME` (exactly `poolhound-YYYYMMDD-HHMMSS.tgz`, never a link) and `ack NAME`, which stamps `/var/lib/poolhound/status/offsite-pull` so `install.sh --check` can say when the last off-site copy was taken. Not used by the Azure deployment |
| `alexa-lambda` | `lambda_function.py`: the Alexa skill's AWS Lambda, which relays each request (a smart-home directive or a custom-skill question) to `/api/voice/alexa` unchanged. Standard library only, no secret, https only, never follows a redirect. `interaction-model.json`: the custom skill's intents, pasted into the Alexa console's JSON editor. Optional; `docs/VOICE.md` has the setup |
| `aqualinkd` | the AqualinkD patch that reads the panel's OWN programs (`GET /api/programs`), `build.sh` that builds and tests it, and `install-pi.sh` with `--check` and `--rollback`. Its README says why it is inside AqualinkD rather than beside it |
| `launchd` | `com.poolhound.backup-pull.plist`: the daily 04:10 schedule for the above, on a Mac. launchd rather than cron because macOS sleeps and cron does not fire while it is asleep — a backup that silently does not happen on the nights it matters. A TEMPLATE: `@@CHECKOUT@@` and `@@HOME@@` are filled by the `sed` in its header at install, because launchd cannot expand `~` and this tree names nobody's home directory |
| `server.env.example` | every setting either deployment reads, marked by which one. `install.sh` writes `.env` for you, so you need this only for the Azure deployment or to edit by hand |
| `server.env` | the Azure deployment's older name for `.env`; gitignored, and still read. Names, not secrets: the secrets stay in Key Vault. It is also the ONLY place this deployment's hostnames and stack path are written down |

## Running it anywhere: the short version

For a server that runs poolhound and nothing else, which is what this expects.
No cloud account, no identity provider, no second repository.

```bash
sudo ./deploy/install.sh
```

Run it on the server, in a checkout that only root and its owner can write
(`install-cron.sh` refuses one writable by others, because cron runs from it
as root). It does, in order:

1. Checks for Docker with the compose plugin, and offers to install it.
2. Checks that ports 80 and 443 are free.
3. Writes `deploy/.env`: `PUBLIC_HOSTS`, `ACME_EMAIL`, `TZ`, `AUTH_MODE`, a
   generated `POOLHOUND_PROXY_SECRET`, and `POOLHOUND_BACKUP_OFFBOX`.
4. Hashes the password with Caddy over stdin into `caddy/users.caddy`.
5. Generates `agent.token`.
6. Builds and starts the stack.
7. Runs `install-cron.sh`.

**CI runs it for real.** `.github/workflows/install.yml` runs this script
unattended on a fresh runner as `pool.localhost` (Caddy signs a `*.localhost`
name with its own authority, so the certificate is the one step it cannot
prove), then checks the public page, the password gate, `--add-user` with a
role, `--roles`, a re-run that must leave `deploy/.env` and the token alone,
and the cron schedule. On any change under `deploy/` or `poolhound/`, and
weekly, because the base images move on their own. The author deploys with
`bootstrap-server.sh`, so without this job nothing exercised the stranger's
path at all.

Caddy gets a certificate for `PUBLIC_HOSTS`, the container seeds `config.toml`
beside the readings on first run and tells you it did, and you set the pool's
volume on the Settings tab. Everything it writes is kept on the next run;
`--reconfigure` asks again.

**`TZ` is the pool's time zone**, and the code reads it: `config.DEPLOY_TZ`
takes `POOLHOUND_TZ`, then `TZ`, and falls back to the author's zone only when
neither names a real zone.

**The last line is what makes it collect.** The collectors, the watchdog, the
six-hourly render and the nightly backup are not services: cron starts each
one through `collect.sh`, in the stack's `poolhound-jobs` service, with its
own memory limit and the server's data and locks. `install-cron.sh` installs
that schedule for this checkout, the log's rotation, and
`/var/lib/poolhound/backups` owned by the containers' user. Without it the
pages are served and nothing new ever arrives. To run one now:
`sudo ./deploy/collect.sh render`; each run is logged to
`/var/log/poolhound-cron.log`, and `sudo ./deploy/install-cron.sh --check`
says whether the installed schedule is this checkout's.

**The username is the identity.** `access.py` decides what each person may do,
keyed on the name in `users.caddy` — so `admins = ["owner"]` under `[access]`
in `config.toml` gives that person everything, and anybody else you add lands
on `view` until you say otherwise.

**A bcrypt hash goes in a FILE, never in the env file.** It contains three `$`
and docker compose interpolates them away, which truncates the hash and rejects
every correct password with a 401 indistinguishable from a wrong one. Measured,
not guessed: the first version of this passed the hash as an environment
variable and the end-to-end test refused the right password.

**`users.caddy` is gitignored.** Missing or empty, nobody can sign in and the
public half still works — the right failure for a forgotten setting.

### Passwords here, or an identity provider

`AUTH_MODE` picks one of two snippets, and they are the only difference:

| `AUTH_MODE` | What signs you in | Needs |
|---|---|---|
| `password` (default) | Caddy checks a bcrypt hash from `users.caddy` | nothing else |
| `forward` | oauth2-proxy, and whatever provider it fronts — Entra ID, Google, anything it speaks | a container at `oauth2-proxy:4180`, a registered application, and `OAUTH2_HOST` |

**Groups from the provider, with `forward`.** Who may do what can come from the
provider as well as from `config.toml`'s address lists. In Entra ID: create
security groups (for example "Poolhound Admins", "Poolhound Operators"), make
sure the app registration oauth2-proxy uses emits them (Token configuration →
groups claim → Security groups), and map each group's **object id** to a level
in `[access.roles]` (see `config/config.example.toml`). oauth2-proxy's default
groups claim already carries them, with `--set-xauthrequest`. A person gets the
higher of their list level and their group's. A membership change reaches
poolhound at that person's next sign-in.

App roles work the same way by value, with `--oidc-groups-claim=roles` — but
that flag changes what EVERY app behind the same oauth2-proxy sees as groups,
and the session cookie is shared, so an app that matches security-group ids
(this deployment's netinventory does) loses them. Groups need no proxy change.

Optionally set `POOLHOUND_ALLOWED_ROLES` in caddy's environment —
comma-separated, no spaces — to turn away at the proxy anybody holding none of
those roles; unset, nobody is turned away. Set it only after everybody in the
address lists also holds a role, or they are turned away too. Several apps can
share one oauth2-proxy and one app registration this way: each vhost asks for
its own roles.


## Backups — what is recoverable, and what is not

The share is the only place the history exists. `bin/backup` writes a dated
tarball of every irreplaceable file to **the host's local disk**, which is the
one place guaranteed to fail separately from the share. Cron runs it at 02:40;
`bootstrap-server.sh --check` grades the newest one and fails if there is none
or it is over 48 hours old.

| | |
|---|---|
| **RPO** | 24 hours — the nightly tarball |
| **RTO** | minutes: `tar xzf` into `/mnt/poolhound` with the container stopped |
| Retained | every tarball from 30 days, then the newest of each of 8 weeks and 12 months, and always the newest — pruned by the job, by the stamp in the name |
| Verified | written to a hidden `.part`, reopened and listed, refused if `samples.csv` has fewer rows than the previous accepted tarball (the new one is kept in `quarantine/`), then renamed into place |
| Names | the directory is the container's to write, so a name's stamp is never believed when it is in the future: `bin/backup`'s retention and baseline, `--check`'s freshness and `pull-backup.sh` all ignore one, and the workstation orders its copies by local arrival, never by name |
| Covers | a corrupting write, a bad migration, a mistaken delete, losing the share |
| Does **not** cover | losing the VM and its local disk — **unless `POOLHOUND_BACKUP_OFFBOX` is set, and it is not** |

That last row is the honest limit, and it is now one environment variable
rather than a paragraph with no instruction in it.

`POOLHOUND_BACKUP_OFFBOX` takes a **directory**, not a protocol: a blobfuse
mount, an SMB mount of another machine, a second Azure Files share, a disk.
Nothing new is installed and nothing holds a credential of its own. The
tarball is written locally first, closed, sized and pruned, and only then
copied — so the fast local copy keeps its RPO and this is the one that survives
the host.

**It refuses a destination on the same filesystem**, by `st_dev` rather than by
name, for either the history or the local backups. A second directory on the
same disk is the original defect wearing the fix's clothes: it reads as
configured, passes every check that counts tarballs, and dies with the host it
was meant to outlive. `st_dev` is the question actually being asked, and it
answers correctly for a bind mount, a symlink and a second path into one volume
— which are the three ways somebody arrives at this by accident.

Unset is an honest state and `--check` says so on every run. A destination that
IS set and holds no recent tarball is a **failure**, not a note: somebody
believes there is a copy off this host and there is not.

```bash
$STACK/poolhound/collect.sh backup          # run one now
ls -t /var/lib/poolhound/backups | head     # what is recoverable
```

## Rotating the agent token

The server accepts two tokens for a stated window, so the Pi and the server can
be moved one at a time with no gap in the only sampler this pool has. The
sequence, what each slot is, and the five things a second slot is refused for (a deadline more than 14 days out among them)
are in [../docs/AGENT-PROTOCOL.md](../docs/AGENT-PROTOCOL.md). `--check` warns
on every run while a rotation is open, because the step people skip is the last
one.

## Proving a request came through Caddy

Identity is an HTTP header. Caddy strips the client's copy and sets the real one
from oauth2-proxy — but that happens on the **vhost**, and a sibling container on
the same docker network does not go through it. Without the secret below,
poolhound trusts any identity header from anything that can open a socket to it,
which on a shared stack is every other service on the host.

```bash
openssl rand -hex 32            # put it in the env file that feeds BOTH services
# deploy/.env on the standalone stack (install.sh generates it there);
# the stack's .env on the Azure deployment:
POOLHOUND_PROXY_SECRET=<the hex>
docker compose up -d caddy poolhound        # both, or the two disagree
./deploy/bootstrap-server.sh --check        # says "proven by a shared secret"
```

It is **opt-in**: unset, nothing changes, and `--check` and `/api/health`
(`proxy_auth: false`) both report the boundary as unproven rather than letting it
look closed. Set it and a sibling container gets `anonymous`; a loopback
workstation is still `local`.

Belt and braces, and better: give poolhound its own docker network with only
Caddy attached. `deploy/compose.yml` (the standalone stack) is the one to edit;
on a merged stack the network lives in the host's own compose file, which this
repository deliberately does not carry.
**Switching, standalone** — one setting and one command:

```bash
sed -i 's/^AUTH_MODE=.*/AUTH_MODE=forward/' deploy/.env
docker compose -f deploy/compose.yml --env-file deploy/.env up -d caddy
```

**Switching, on a host where poolhound shares Caddy with other services:**

```bash
sed -i 's/^AUTH_MODE=.*/AUTH_MODE=forward/' deploy/.env
ssh "$SERVER_IP" 'sudo bash -c "
  cd $STACK
  cp poolhound/src/deploy/caddy/auth-forward.caddy sites/00-poolhound-auth.caddy
  docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile </dev/null
  docker compose exec -T caddy caddy reload   --config /etc/caddy/Caddyfile --adapter caddyfile </dev/null"'
```

**Validate before you reload, always.** On a shared host every other vhost
rides on that config: a Caddyfile that fails to adapt takes all of them down,
not just this one.

**PIN `AUTH_MODE` rather than relying on the default.** An install that leaves
it unset gets whatever the reader that happens to bring it up falls back to —
and those two readers disagreed once, so a standalone bring-up of an
Entra-backed install would have swapped the sign-in for a bcrypt file nobody
had written. `bin/selftest` now asserts every reader states the same default,
but the setting being explicit is the thing that makes it a decision rather
than an accident.

**The two mechanisms are interchangeable by construction.** Each defines the
same two Caddy snippets — `poolhound_auth` (what gates the private routes) and
`poolhound_identity` (how `/` and `/api/health` learn who you are without
turning anyone away). The vhost imports both names and has no opinion about
how identity arrives, so the route list stays in one file. `bin/selftest`
compares the names the vhost imports against the names *every* snippet
defines, because a name missing from one of them breaks only the mode you are
not currently running.

Both set the same identity header, which is the seam poolhound actually reads —
`access.py` never learns which one ran. And both leave `/api/agent/*` alone:
the Pi authenticates with a bearer token at the application, because a daemon
cannot satisfy a sign-in page.

**The route list lives in `poolhound.caddy` only.** Two Caddyfiles, one per
auth mechanism, would be two routing tables that can disagree about which paths
are private — and `bin/selftest` compares that list against `access.NEEDS` by
reading one file.

### Secrets without a cloud

`vault.py` tries Azure Key Vault, then an encrypted store, then a mode-600
file. `compose.yml` sets no `POOLHOUND_KEYVAULT`, so a standalone install uses
the encrypted store in its own volume and needs no Azure at all. Set the
WaterGuru and Leslie's logins on the Settings tab; nothing else is required.

## Naming the door a panel change came through

The agent watches the panel and pushes a sample the moment anything changes, so
**every** change is captured whichever of the six doors it came through —
AqualinkD's own UI, poolhound local (the optional page on the Pi), `aquapda_sim`, `aqmanager`, the
wall remote, the keypad, or the panel's own schedules. That needs no
configuration and is what the agent does on its own.

Naming *which* door is optional, and only a door wired to say so can do it. The
agent listens on `127.0.0.1:8791` for a claim (`POOLHOUND_CLAIM_PORT` in
`/etc/poolhound/agent.env` moves it; the first default, 8788, was already
taken on the Pi this runs on):

```
POST /claim   {"door": "pool.html"}
```

It records the claim and nothing else: there is no path from that port to the
panel, to the server's write API, or to any credential. A door must be listed in
`commands.DOORS` to be recorded at all, and what reaches the audit log is
`door:<name>` — never an identity, because the claim arrives from an
unauthenticated page and a name nothing verified is worse in an append-only log
than no name at all.

**Two pieces live outside this repository, and nothing here can check them.**
That is stated rather than hidden: `bin/selftest` gates what is in the tree, and
these are on the Pi. Both have been wired on the author's Pi since 2026-10-08,
and they are kept with that Pi's own configuration, not here. A copy of the
page that makes the call is `deploy/poolhound-local.html` — a reference and the
subject of the landing page's picture, not something any script installs, so
the Pi's own copy is still the one that runs and the two can differ.

1. **A reverse-proxy hop**, because a browser cannot reach the Pi's loopback — a
   phone's `127.0.0.1` is the phone. The Pi's web server already proxies
   `/poolapi/` to AqualinkD; this is the same idea pointed at the agent. In
   Caddy, rewritten rather than stripped, because the agent answers only
   `POST /claim`:

   ```
   handle /poolclaim {
       rewrite * /claim
       reverse_proxy 127.0.0.1:8791
   }
   ```

   **And send the page with `Cache-Control: no-cache`.** Without it iOS picks a
   lifetime from `Last-Modified`, and a copy added to the Home Screen — no
   address bar, no reload — went on showing the previous page long after
   Safari had the new one: an updated page with a salt-cell control appeared
   on the desktop and not on the phone. `no-cache` still caches; every open
   revalidates on the ETag and an unchanged page costs a 304. In Caddy:

   ```
   @pages path / /index.html /pool.html /manifest.json
   header @pages Cache-Control "no-cache"
   ```

   A Home Screen copy that is already stale has its own storage and will not
   ask again until its guessed lifetime runs out; remove it and add it again.

2. **One call from the page**, before every command. It must never block the
   command: wait at most a moment for it, swallow any failure, then act. A
   claim that does not arrive costs the door's name, not the record of the
   change, and a poolhound local that cannot switch the pump while the agent restarts
   is the wrong trade. It is awaited briefly rather than fired and forgotten so
   that it lands before the change it explains; the agent holds it for 60s
   (`CLAIM_TTL`) and attaches it to the next change it sees.

   ```js
   function claim() {
     var ctl = new AbortController();
     var t = setTimeout(function () { ctl.abort(); }, 1500);
     return fetch('/poolclaim', {method: 'POST', cache: 'no-store',
       signal: ctl.signal, headers: {'Content-Type': 'application/json'},
       body: JSON.stringify({door: 'pool.html'})})
       .catch(function () { return null; })
       .then(function () { clearTimeout(t); });
   }
   // then: claim().then(function () { return send(path, value); })
   ```

**Checking it, without writing a false row.** A made-up door is refused before
anything is recorded, so it proves the route reaches the agent and leaves the
log alone:

```bash
curl -s -X POST -H 'Content-Type: application/json' \
     -d '{"door":"probe"}' http://<pi>/poolclaim
# {"error": "unknown door"}  → 400: route and agent both up
# 502 from the web server     → the agent is not listening
```

Do not probe with a real door name. The claim would stand for a minute and be
attached to whatever the panel did next.

If either is missing, changes from that page are still captured — the audit row
just reads `no door said it was theirs`, which is the honest answer.

### poolhound local's activity list

The same port answers one read, `GET /activity`: the last 200 things that
happened at the panel, newest first, each with what changed and which way it
came — `poolhound app` for a command this agent executed, the door's name for
a claimed change, `panel or AqualinkD` for the rest. A change the app just
caused is not listed a second time when the watcher sees it arrive. It never
carries who sent a command; see `docs/THREAT_MODEL.md`, B4.

It lives in `/run/poolhound/activity.json`, so it survives the agent
restarting and every deploy, and starts empty after the Pi reboots. Nothing is
written to the card. While the agent is not running nothing is recorded at
all — the panel keeps no log of its own to fill the gap from.

The page reaches it through the same kind of hop as the claim:

```
handle /poolactivity {
    rewrite * /activity
    reverse_proxy 127.0.0.1:8791
}
```

### Scenes and schedules at the pool

poolhound local has the same scenes and schedules as the poolhound app, so a
household without the server loses nothing (`docs/LOCAL-AND-SYNC.md`): the
Run/Stop button that follows the panel, and the Switch off later card, whose
presets send `in_min` so the Pi counts the delay on its own clock. The
agent keeps them in `/var/lib/poolhound` (its systemd `StateDirectory`),
written only when one changes, and **the Pi runs them**: every schedule, every
"then switch off after", the household max-on. For what it runs by itself it
wakes the panel first and judges each press by what the panel reports
afterwards, not by AqualinkD's 200.

Edits from either page meet at the agent's next sync with the server: only
when something changed, and the later change wins. The page talks only to the
agent, never to AqualinkD, for these:

```
handle /poollocal* {
    uri replace /poollocal /local
    reverse_proxy 127.0.0.1:8791
}
```

`GET /poollocal` is the whole view: scenes, schedules, pending automatic offs,
what the schedules did, and the runner's health. It never says WHO: an
address on a schedule made in the app is shown as "poolhound app". The edits
are `POST /poollocal/{scene/save, scene/delete, scene/run, scene/stop,
schedule/create, schedule/cancel, setpoint, all_off, press}` and need the `X-Poolhound-Local: 1` header and a JSON body,
which makes a browser ask before sending them from any other site; the agent
never says yes. They are also refused unless the page reached the Pi by an IP
address, `localhost` or a `.local` name (`pool-pi.local`): a site
that points its own name at the Pi (DNS rebinding) would otherwise count as
the same site. Another name the house uses goes in `POOLHOUND_LOCAL_HOSTS`
(comma-separated) in `/etc/poolhound/agent.env`: a bare name such as
`pool-pi`, or a Tailscale name.
`setpoint` (`{"device": "Pool_Heater", "value": 84}`) is a setpoint set from
the page. The agent checks it as it checks a command from the app (range,
cooldown, and `read_only`, which is why the pump speed is refused on a PDA
panel), answers 202, then wakes the panel, presses and reads it back, and
lists the result under Activity. The page sends it from two boxes: the salt
cell's output (`SWG/Percent`, 0–100%, asked about first at 0%) and the pump
speed (hidden where it is read-only).
`all_off` (`{}`) is the page's **Everything off**, under the circuits: the
app's all_off, run by the agent so it keeps the agent's order (heaters
first, the pump last) and reports each circuit that did not go off. It is
marked before anything is pressed, so a scene under way sends no further
ON, and it has a slot of its own: it never waits behind the scene it stops.
It is the page's only one: the status bar's browser-driven **All off** is
gone.
`press` (`{"device": "Pool_Heater", "value": 1}`) is a circuit's On or Off.
The page used to PUT every press straight to AqualinkD, which skipped the
Guard's heater cooldown and the app's "then off after"; now it asks the
agent first, which checks it as it checks a press from the app, adds the
app's default off after to an ON (`[schedule.auto_off]`, listed under
Switch off later and cancellable there), answers 202, then wakes, presses
and reads back. A refusal is shown, never routed around. The page goes
straight to AqualinkD only when the agent does not answer, has no `press`
route (an older agent), or answers 422 `direct` for a circuit it does not
switch (the solar valve).
**An off that does not take is said.** A person's Off that fails on the Pi
-- a circuit, a scene's Stop, Everything off -- becomes a serious "Not
switched off" row in the runner's history, which the server sends once the
Pi's state reaches it, and an automatic off (`press`) for each circuit the
panel reports, sent again until a reading says it is off
(`schedule.failed_off`).
The page's **Reload page** reloads the page itself, which a copy saved to a
phone's home screen has no other way to do; **Refresh** only re-reads the
panel. It also reloads itself after an hour in the background or twelve
hours on screen, unless a press is waiting on its read-back, a scene or
schedule form is open, or something is typed in a box.
The same rule covers the claim and the activity list. Anyone on the house network
can edit them, as anyone there can already switch the heater through
AqualinkD.

## Why this directory has no real hostnames in it

This repository is public. The vhost and the crontab are **templates** carrying
`@@PLACEHOLDERS@@`, and `bootstrap-server.sh` fills them from `deploy/.env` (or `server.env`) when it
installs them — `PUBLIC_HOSTS` and `OAUTH2_HOST` into the Caddyfile, `STACK`
into the cron lines. A placeholder that survives installation stops the deploy,
because a Caddyfile with `@@PUBLIC_HOSTS@@` in its site address will not adapt
and failing here names the setting rather than a line number.

`server.env` is gitignored and is the only place this deployment's names are
written down. Keeping it in a small private directory and symlinking it in is
the arrangement that works:

```bash
ln -sf ~/code/poolhound-private/deploy/server.env deploy/server.env
```

There is deliberately **no second, concrete copy** of the vhost kept anywhere.
Two routing tables that can disagree is the drift the four gates exist to
prevent, and no gate can see across two repositories. `bin/selftest` asserts
that no tracked file names a real host or this deployment's stack directory, so
the property cannot quietly stop being true.

## Two traps worth reading before editing

**Caddy sorts bare directives into its own order**, not the order written. A
`request_header -X-…` written before `forward_auth` runs *after* it and deletes
the identity that had just been established. That is why the vhost is one
`route` block. Verify any change against the adapted JSON, not the source:

```bash
docker compose exec caddy caddy adapt --config /etc/caddy/Caddyfile | python3 -m json.tool
```

The eight header DELETEs must appear **before** the oauth2-proxy hop.

**`sudo wc -l < file` does not work.** The shell opens the redirect as the
unprivileged user before sudo runs, so a root-readable file reports "Permission
denied" — which once made the verifier announce that 390 intact readings were
missing. Use `sudo cat file | wc -l`.

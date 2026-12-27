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
  port 80 before it issues the certificate. Can't open them (CGNAT, or an ISP
  that blocks them)? See [No open ports?](#no-open-ports-use-a-tunnel).
- [ ] A **DNS name** (for example `pool.example.com`) points at its public
  address.
- [ ] **git** is installed. Docker is optional, because the installer offers
  to install it.

**The Pi.** Any Raspberry Pi on the house network, next to the panel. The
controller half works with **Jandy AquaLink panels only**, because it talks
to the panel through [AqualinkD](https://github.com/aqualinkd/AqualinkD),
which speaks Jandy's RS485 protocol. Any other panel: skip the Pi.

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

Then it writes `deploy/.env`, pulls or builds and starts the stack, installs the
collectors' cron schedule and waits until the site answers on https. Sign in
as `owner` with that password.

It also generates the **agent token**, the shared secret the Pi presents.
Keep the terminal open: the last lines show how to read the token for step 2.

### No open ports? Use a tunnel

If the internet cannot reach your server on 80 and 443, the server can reach
out to Cloudflare instead, and nothing on it listens publicly. You need a
free Cloudflare account with your domain on it.

1. In the [Cloudflare Zero Trust dashboard](https://one.dash.cloudflare.com/),
   go to **Networks → Tunnels → Create a tunnel**, choose **Cloudflared**, and
   name it.
2. Copy the **token**: the long string at the end of the install command it
   shows. Don't run that command; poolhound runs cloudflared itself.
3. Add a **public hostname** (newer dashboards call it a published application
   route): your hostname, service type **HTTP**, URL **`caddy:80`**.
4. In the domain's own settings (**SSL/TLS → Edge Certificates**), turn on
   **Always Use HTTPS**, so a visit over plain http is sent to https before
   a password can be typed. poolhound's Caddy redirects such a visit as well,
   and `--check` warns when only Caddy did it.
5. On the server, run `sudo ./deploy/install.sh` and paste the token when it
   asks "No open ports?" (nothing is shown as you type). It then skips the
   email question and the port check, because no certificate is needed here.
   Unattended, put the token in a file only root can read and run
   `sudo env POOLHOUND_TUNNEL_TOKEN_FILE=/root/tunnel.token ./deploy/install.sh`.
   That keeps the token off the command line, where any user could see it
   with `ps`.

The token goes into `deploy/.env` (readable by root only) and nowhere else.
To go back to open ports: `sudo env POOLHOUND_TUNNEL_TOKEN=off ./deploy/install.sh --reconfigure`.

**What this trusts.** Cloudflare terminates HTTPS, so Cloudflare can see
everything that crosses it: the pages, your readings, and the sign-in
password each time a browser sends it. poolhound's own sign-in still guards
every private page and control either way. For a second lock, put
**Cloudflare Access** in front of the hostname too (Access → Applications in
the same dashboard). Use it as well as poolhound's sign-in, never instead of
it. The Pi's agent then talks through Cloudflare as well; leave
`/api/agent/*` outside any Access policy, because the agent cannot complete
a browser sign-in.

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
- the pool's time zone;
- **water meters, optional**: if you read a fill meter, a drain meter or a
  drain valve through Home Assistant, its address, each one's entity id, the
  unit they count in (`L` for a RESTMO, whatever Home Assistant's label says),
  and a long-lived token. Make a Home Assistant user for poolhound that is not
  an administrator, sign in as it and create the token under its profile.
  That user can still switch devices, the drain valve included; poolhound only
  reads with it, unless you also give the valve's run timer (a `number.`
  entity, `..._watering_duration` on a Diivoo valve), which lets the Control
  tab open the drain for a set number of minutes. Press Enter at the first
  question to skip all of this.

It checks that AqualinkD answers, creates a `poolhound` system user, writes
`/etc/poolhound/` and installs and starts the agent. Within a minute or two
the server's Control tab shows the panel.

Last, it says **which AqualinkD you have**. Stock AqualinkD switches the
circuits and runs its own schedules, and that is enough for poolhound. The
patched build in [deploy/aqualinkd/](deploy/aqualinkd/README.md) adds the
panel's own programs to the Control tab and closes a hole in stock v3.1.0's
schedule save, which any web page open on the house network can use to run a
command as root on the Pi. If you keep stock, keep that Pi's network trusted.

## 3. After the install: finish setting up

Home shows a **Finish setting up** card listing whatever is still missing,
and each line goes away once it is done:

- **Pool volume. Needed:** every dose is a quantity per gallon. Trace the pool
  on the **Pool volume** tab, or type the volume in **Settings**.
- **Where the pool is:** a postal code in **Settings** turns on the weather
  (rain, air temperature) and the calcium-and-rain estimate.
- **Lab results:** add a WaterGuru and/or Leslie's login under **Logins**.
  The collectors pick them up on their next run.
- **Alerts by email:** add the mail relay's login under **Logins**, then set
  the relay and who is notified under **Notifications**.
- **More people, and what each may do:** on the server,

  ```bash
  sudo ./deploy/install.sh --add-user NAME --role operate   # or view, admin
  sudo ./deploy/install.sh --set-role NAME admin            # change it later
  sudo ./deploy/install.sh --roles                          # who may do what
  ```

  `view` sees everything and changes nothing; `operate` also switches the
  equipment, logs doses and edits schedules; `admin` also changes settings and
  logins. Until anyone is given a role, everyone who signs in is an admin.
  The first role you give also lists you (the first person set up) as an
  admin, so you cannot lock yourself out. Run `--add-user` again with the same
  name to change that person's password.
- **Alexa or Google Home, optional:** off until `[voice] enabled = true` in
  the data directory's `config.toml`. Each needs a client id and secret you
  choose, stored under **Logins**, plus a skill or project you make in that
  company's console. [docs/VOICE.md](docs/VOICE.md) lists every field. A
  heater lit by voice is refused until you choose otherwise on the
  **Settings** tab, and only the owner and operators can link a speaker.
  For Alexa, also store the skill's **Alexa events** pair (its Permissions
  page, *Send Alexa Events*) so Alexa is told when a device changes; without
  it Alexa answers "is the pump on" from a stale copy.

## Updating

```bash
git pull && sudo ./deploy/install.sh        # on the server
git pull && sudo ./deploy/install-pi.sh     # on the Pi
```

Both keep your settings. Add `--reconfigure` to either to be asked again.
The **Collection** tab says when a newer release is out: once a day the server
asks GitHub, which sees its IP address. Turn that off in **Settings**.

**On the server an update is a pull when a verified image exists, a build
otherwise.** If your clone came from GitHub and that repository has published
an image for exactly the commit you are on (`ghcr.io/<owner>/<repo>:<commit>`,
which `.github/workflows/image.yml` builds on every push to main, with a
signed record of which repository, workflow and commit built it), and
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) v3
or later is installed, the installer checks that record and pulls the image
by its digest: seconds rather than minutes, and no risk of a 1 GB server
running out of memory mid-build. Otherwise (no cosign, local edits, a commit
not on main, a record that does not check out) it builds as before and says
why in one line. It never installs cosign for you, and never pulls or runs an
image it has not verified. `sudo env POOLHOUND_BUILD=1 ./deploy/install.sh`
always builds. If you publish your own fork: the repository must be public
(the workflow runs only there, because GitHub stores the signed record only for
public repositories on ordinary plans), and GitHub creates the image package
**private**, so make it public once (the package's page, **Package
settings**, **Change visibility**, **Public**). Until you do, everyone else's install builds.

## Is it working?

```bash
sudo ./deploy/install.sh --check
```

It is read-only and grades the stack, the site and its certificate, the
private page's sign-in, the Pi's connection, each collector's last run, the
backups and the disk: ✗ is broken (and the command exits non-zero), ! is worth
knowing. The same questions by hand:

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
| The Collection tab says the water meters are `late` or `failed` | `journalctl -u poolhound-agent \| grep meters` says why: a setting it refused, a token Home Assistant no longer accepts, or a meter Home Assistant cannot see. Run `sudo ./deploy/install-pi.sh --reconfigure` to change the settings. |
| The agent log says `401` | The token on the Pi does not match the server's. Run `sudo ./deploy/install-pi.sh --reconfigure` and paste it again. |
| The agent log says it cannot reach AqualinkD | AqualinkD is not running or not on port 8000. Check `curl http://127.0.0.1:8000/api/devices` on the Pi. |
| The pages load but nothing new arrives | The cron schedule is missing. Run `sudo ./deploy/install-cron.sh`. |
| Tunnel: "cloudflared has no connection", or the site does not answer through Cloudflare | No connection means the token is wrong: copy it again and run `sudo ./deploy/install.sh --reconfigure`. If cloudflared is connected but the site does not answer, the public hostname must point at `http://caddy:80`. |

## Backups and restore

Every night at 02:40 UTC the server writes a dated tarball of the whole
history to `/var/lib/poolhound/backups`. That copy is on the same machine, so
keep one somewhere else too. From another Linux machine or a Mac with a
checkout, make a key that can fetch backups and do nothing else:

```bash
ssh-keygen -t ed25519 -N '' -f ~/.ssh/poolhound-backup    # other machine; prints nothing secret
sudo ./deploy/install.sh --add-backup-key 'ssh-ed25519 AAAA... you@laptop'   # server: the .pub line
export POOLHOUND_PULL_FROM=poolhound-backup@pool.example.com POOLHOUND_PULL_KEY=~/.ssh/poolhound-backup
./deploy/pull-backup.sh && ./deploy/pull-backup.sh --install-schedule  # other machine: daily
```

The first pull trusts the server's host key and refuses it if it ever
changes. Copies land in
`~/Backups/poolhound` (0700). `sudo ./deploy/install.sh --check` warns until
a copy has been pulled, and again if none has arrived for three days. Or set
`POOLHOUND_BACKUP_OFFBOX` in `deploy/.env` to a mount on another machine.

To restore, on this server or a fresh one installed as above:

```bash
sudo ./deploy/install.sh --restore /path/to/poolhound-YYYYMMDD.tgz
```

It reads the tarball first and refuses one with no pool history in it, or
with a path that would land outside the data volume. It asks you to type
RESTORE, copies the current history aside to
`/var/lib/poolhound/backups/pre-restore-*.tgz` (restore that file the same way
to undo it), unpacks, restarts and rebuilds the pages.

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

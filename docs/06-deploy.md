# 6. Deployment

One box, one service, ten timers.

## The service

```ini
[Service]
User=idio
WorkingDirectory=/home/idio/idioteque
EnvironmentFile=/etc/idioteque/env
ExecStart=/usr/bin/python3 -m idioteque.main serve
Restart=always
RestartSec=5
```

`serve` is a `while True` around a 50-second Telegram long poll. Any exception
prints a traceback, sleeps 5 seconds and continues — *transient faults back
off, they do not kill the process.*

## The timers

Every one runs `python3 -m idioteque.main <verb>` and exits.

| unit | cadence | verb | what it does |
|---|---|---|---|
| `idioteque-alarms` | every minute | `alarms` | fires due alarms, pre-alerts 30 min before calendar events, re-renders the page |
| `idioteque-outbox` | every 30 s | `outbox` | drains the queue from the page |
| `idioteque-web` | every 30 s | `web` | publishes rendered state to Redis |
| `idioteque-watchdog` | every 5 min | `watchdog` | is the main loop alive |
| `idioteque-mail` | every 2 min | `mail` | IMAP pull, then triage |
| `idioteque-sync` | every 10 min | `sync` | git commit + push the life repo, then off-site |
| `idioteque-gcal` | every 15 min | `gcal` | calendar cache |
| `idioteque-ics` | every 6 h | `ics` | Moodle deadlines |
| `idioteque-whoop` | 8×/day | `whoop` | recovery, sleep, strain |
| `idioteque-brief` | 07:30 | `brief` | the morning push |

`Persistent=true` on the pulls, so a missed run after a reboot catches up.
`Persistent=false` on alarms, outbox and watchdog — a catch-up firing of those
is noise or worse.

## The watchdog

Its own process, on its own timer, talking to Telegram directly, **sharing not
one line with the failing path**:

```python
def watchdog():
    """Tell the user when the agent has gone quiet.

    On 22 Aug 2026 serve stopped answering and kept running: the process was
    up, systemd said active, and nothing surfaced it for 28 hours. Silence
    that looks like health is the worst failure this system can have, because
    the whole point is that you stop checking.
    """
```

`serve` writes a heartbeat on every completed poll. Twelve minutes without one
is unambiguous (the poll is 50 seconds). It says it once, then once every six
hours — never nags — and re-arms itself when the loop recovers.

## First run

`setup.sh` is forty lines, idempotent, and does the whole thing:

```bash
timedatectl set-timezone ...
apt-get install -y git ufw python3-yaml

ufw default deny incoming && ufw allow OpenSSH && ufw --force enable

useradd -m idio
mkdir -p /etc/idioteque /srv/git

# bare repos: the VPS is the git hub — the laptop clones over SSH
for r in life idioteque; do git init -q --bare /srv/git/$r.git; done

# life repo from the blank template, first run only
git clone /srv/git/life.git /home/idio/life
cp -rn deploy/life-template/* /home/idio/life/
echo "ledger.jsonl merge=union" > /home/idio/life/.gitattributes

cp deploy/idioteque*.{service,timer} /etc/systemd/system/
systemctl daemon-reload && systemctl enable ...
```

Then fill `/etc/idioteque/env` and `systemctl start idioteque`.

Two details in there matter more than they look:

**`ledger.jsonl merge=union`.** The ledger is append-only, so a git merge of
two divergent copies is just the union of the lines. Concurrent writes from
the box and a laptop are safe by construction.

**`chown root:idio /etc/idioteque/env && chmod 640`.** The service user can
read the secrets and cannot write them.

## Shipping a change

The push alone changes nothing — there is no post-receive hook, deliberately:

```bash
git push vps main
```
```bash
sudo -u idio git -C /home/idio/idioteque pull --ff-only
cp /home/idio/idioteque/deploy/idioteque*.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl restart idioteque.service
```

`setup.sh` would also install the units and is idempotent, but it runs
`apt-get` and rewrites firewall rules — too heavy for a code change.

## Configuration

`deploy/env.template` is the complete list, and every value in it is blank:

```
# /etc/idioteque/env — root:idio 0640. Every value here is a secret or a
# deployment fact; nothing behavioural lives here (see idioteque/config.py).

# --- required ---------------------------------------------------------------
TELEGRAM_TOKEN=
OPENROUTER_API_KEY=
ALLOWLIST_IDS=             # comma-separated chat ids. Everything else is dropped.

# --- paths ------------------------------------------------------------------
IDIOTEQUE_LIFE=/home/idio/life
IDIOTEQUE_DB=/home/idio/.idioteque/db.sqlite
IDIOTEQUE_TZ=America/New_York

# --- model ------------------------------------------------------------------
MODEL_WORKHORSE=
MODEL_FALLBACKS=           # comma-separated; deliberately across providers
REASONING_EFFORT=low

# --- connectors (each is optional; missing = "not configured", not an error) -
MOODLE_ICS_URL=
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
WHOOP_CLIENT_ID=
WHOOP_CLIENT_SECRET=
MAIL_USER=                 # full address
MAIL_APP_PASSWORD=         # app password, needs 2-Step Verification on
MAIL_IMAP_HOST=imap.gmail.com

# --- the web surface --------------------------------------------------------
UPSTASH_REDIS_REST_URL=
UPSTASH_REDIS_REST_TOKEN=

# --- body targets (also defaulted in config.py) -----------------------------
KCAL_TARGET=
PROTEIN_TARGET=
WEIGHT_START_LB=
WEIGHT_GOAL_LB=
```

Everything else — weights, caps, horizons, the model chain — is in
`idioteque/config.py`, in one screen, with a comment on each explaining that
it is a **preference rather than a derivation**. There is no derivable optimum
for "how many live commitments is too many", and the file says so.

## Backups

`sync` pushes the life repo to a bare repo on the same box, then to an
off-site remote — and the off-site push gets its **own status row**:

> Until 24 Aug the only two copies of the ledger were the working tree and a
> bare repo on the same disk, which is not a backup, it is a second filename.
> A backup that has quietly not run for a month is worse than no backup,
> because you think you have one.

## Verifying without polluting the ledger

A trick worth stealing. To prove the whole web→queue→box→ledger path is live,
`LPUSH` a deliberately **invalid** intent onto `idioteque:outbox` and start the
outbox unit. `journalctl` shows the refusal message, `_apply` skips it, the
ledger line count does not move — and you have tested every hop without
writing anything you then have to clean up.

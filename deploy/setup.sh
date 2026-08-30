#!/bin/bash
# Idioteque server setup — run as root on fresh Ubuntu 24.04. Idempotent.
set -euo pipefail

timedatectl set-timezone America/New_York
apt-get update -qq && apt-get install -y -qq git ufw python3-yaml >/dev/null

ufw default deny incoming >/dev/null; ufw default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null; ufw --force enable >/dev/null

id -u idio &>/dev/null || useradd -m -s /bin/bash idio
mkdir -p /etc/idioteque /srv/git
[ -f /etc/idioteque/env ] || cp /home/idio/idioteque/deploy/env.template /etc/idioteque/env
chown root:idio /etc/idioteque/env && chmod 640 /etc/idioteque/env

# bare repos: the VPS is the git hub — laptop clones over SSH
for r in life idioteque; do
  [ -d /srv/git/$r.git ] || git init -q --bare /srv/git/$r.git
done
chown -R idio:idio /srv/git

# life repo working copy from template (first run only)
if [ ! -d /home/idio/life ]; then
  sudo -u idio git clone -q /srv/git/life.git /home/idio/life
  cp -rn /home/idio/idioteque/deploy/life-template/* /home/idio/life/
  echo "ledger.jsonl merge=union" > /home/idio/life/.gitattributes
  touch /home/idio/life/ledger.jsonl
  cd /home/idio/life && sudo -u idio git add -A && \
    sudo -u idio git -c user.name=idioteque -c user.email=idio@localhost \
      commit -qm "life: initial scaffold" && sudo -u idio git push -q origin master
fi
chown -R idio:idio /home/idio/life

cp /home/idio/idioteque/deploy/idioteque*.service /home/idio/idioteque/deploy/idioteque*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q idioteque.service idioteque-brief.timer \
  idioteque-alarms.timer idioteque-watchdog.timer idioteque-ics.timer \
  idioteque-sync.timer idioteque-gcal.timer idioteque-web.timer idioteque-outbox.timer \
  idioteque-mail.timer
echo "setup done — fill /etc/idioteque/env then: systemctl start idioteque"

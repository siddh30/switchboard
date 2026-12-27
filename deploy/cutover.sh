#!/usr/bin/env bash
# Hand your Hermes Discord bot to Switchboard. Undo with deploy/rollback.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
HERMES="$HOME/.hermes"

# Copy the bot token and allowed users without printing them.
[ -f .env ] || install -m 600 .env.example .env
python3 - "$HERMES/.env" .env <<'PY'
import sys
source, target = sys.argv[1], sys.argv[2]
read = lambda p: dict(l.strip().split("=", 1) for l in open(p)
                      if "=" in l and not l.startswith("#"))
hermes, ours = read(source), read(target)
for theirs, mine in (("DISCORD_BOT_TOKEN", "DISCORD_TOKEN"),
                     ("DISCORD_ALLOWED_USERS", "ALLOWED_USER_IDS"),
                     ("DISCORD_HOME_CHANNEL_THREAD_ID", "ALLOWED_CHANNEL_IDS")):
    value = hermes.get(theirs, "").strip().strip("\"'")
    if value and not ours.get(mine):
        ours[mine] = value
with open(target, "w") as f:
    f.writelines(f"{k}={v}\n" for k, v in ours.items())
PY
chmod 600 .env

[ -f "$HERMES/config.yaml.before-switchboard" ] || cp "$HERMES/config.yaml" "$HERMES/config.yaml.before-switchboard"
hermes config set platforms.discord.enabled false
systemctl --user restart hermes-gateway

mkdir -p "$HOME/.config/systemd/user"
cp deploy/switchboard.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable switchboard
systemctl --user restart switchboard

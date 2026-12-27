#!/usr/bin/env bash
# Give the Discord bot back to Hermes.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
systemctl --user disable --now switchboard
hermes config set platforms.discord.enabled true
# Otherwise Hermes believes its slash commands are still registered.
rm -f "$HOME/.hermes/gateway/discord_command_sync_state.json"
systemctl --user restart hermes-gateway
echo "Hermes has the bot again."

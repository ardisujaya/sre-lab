#!/usr/bin/env bash
# Connect the alerts to a Telegram bot. Run it on your own computer.
# First make a bot with @BotFather, open its chat, and press Start.
# The token is never shown, and never saved on this computer.
set -euo pipefail
cd "$(dirname "$0")"

SERVER=$(grep -A9 '^\[server\]' inventory.ini | grep -m1 ansible_port)
on_server() {
  ssh -o ConnectTimeout=10 -i ~/.ssh/sre-lab-server \
    -p "$(grep -oE 'ansible_port=[0-9]+' <<<"$SERVER" | cut -d= -f2)" "ardi@${SERVER%% *}" "$@"
}
# The address holds the token, so curl reads it from its input. Programs on this
# computer could otherwise see it in the list of running commands.
telegram() { printf 'url = "https://api.telegram.org/bot%s/%s"\n' "$TOKEN" "$1" | curl -sS -K - "${@:2}"; }

read -rsp "Paste the bot token (it stays hidden), then press Enter: " TOKEN; echo
[[ $TOKEN =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || { echo "That is not a bot token."; exit 1; }

ANSWER=$(telegram getMe) || { echo "Could not reach Telegram. Check your internet connection."; exit 1; }
[[ $ANSWER == *'"ok":true'* ]] || { echo "Telegram refused this token. If you used /revoke, paste the newest one from @BotFather."; exit 1; }
BOT=$(grep -oE '"username":"[^"]+' <<<"$ANSWER" | cut -d'"' -f4)

echo "The token works. Now open https://t.me/$BOT and send it any message. Waiting up to 2 minutes..."
CHAT=
for _ in {1..40}; do
  ANSWER=$(telegram getUpdates || true)
  CHAT=$(grep -oE '"chat": *\{"id": *-?[0-9]+' <<<"$ANSWER" | tail -1 | grep -oE '[-]?[0-9]+$' || true)
  [[ $CHAT ]] && break
  sleep 3
done
if [[ -z $CHAT ]]; then
  echo "No message arrived at @$BOT."
  # Telegram's own explanation, if it gave one. It never contains the token.
  grep -oE '"description":"[^"]*' <<<"$ANSWER" | cut -d'"' -f4 || true
  exit 1
fi

on_server sudo k3s kubectl apply --server-side -f - <<YAML
apiVersion: v1
kind: Secret
metadata: {name: telegram, namespace: monitoring}
stringData: {token: "$TOKEN", chat: "$CHAT"}
YAML

telegram sendMessage -o /dev/null --fail -d chat_id="$CHAT" -d text="Alerts from sre-lab will arrive here."
echo "Done. The bot just sent you a message. If it didn't reach you, someone else wrote to the bot last: send it a message and run this again."

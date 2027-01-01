#!/usr/bin/env bash
# Send one Telegram message through the Bot API. Usage: telegram-send.sh SUBJECT <body
# Settings: ALERT_TELEGRAM_BOT_TOKEN and ALERT_TELEGRAM_CHAT_ID, from the environment, else from the control dir's stack.env
# (ubuntu 0600, so root and ubuntu units can read it; parsed as data, never sourced). They are never put in process
# arguments or printed. Exit 0 when delivered, 1 when not; the reason goes to stderr (the journal).
set -euo pipefail
set +x
export LC_ALL=C.UTF-8 # count characters, not bytes
[ $# -eq 1 ] || { echo "Usage: $0 SUBJECT <body" >&2; exit 2; }
subject=$1
body=$(cat)
stack=${BUTLER_IAC_CONFIG:-/home/ubuntu/.config/butler-iac}/stack.env

setting() { # $1 key; builtins only, so the value never reaches another process's arguments
  local v=${!1:-} line
  if [ -z "$v" ] && [ -r "$stack" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      [[ $line != "$1="* ]] || v=${line#*=}
    done <"$stack"
    if [[ $v =~ ^\"(.*)\"$ || $v =~ ^\'(.*)\'$ ]]; then v=${BASH_REMATCH[1]}; fi
  fi
  printf %s "$v"
}

bot_api() {
  local token chat text out rc=0 status reason
  token=$(setting ALERT_TELEGRAM_BOT_TOKEN)
  chat=$(setting ALERT_TELEGRAM_CHAT_ID)
  [ -n "$token" ] && [ -n "$chat" ] || { echo "telegram: ALERT_TELEGRAM_BOT_TOKEN / ALERT_TELEGRAM_CHAT_ID not set" >&2; return 1; }
  # Strict shapes: anything else could add lines to the curl config below.
  [[ $token =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || { echo "telegram: ALERT_TELEGRAM_BOT_TOKEN is malformed" >&2; return 1; }
  [[ $chat =~ ^(-?[0-9]+|@[A-Za-z0-9_]+)$ ]] || { echo "telegram: ALERT_TELEGRAM_CHAT_ID is malformed" >&2; return 1; }

  # iconv drops a character that a caller's `head -c` cut in half (Telegram rejects invalid UTF-8).
  text=$(printf '%s\n\n%s' "$subject" "$body" | iconv -c -f UTF-8 -t UTF-8) || true
  text=${text:0:4096} # Telegram's limit
  text=${text//\\/\\\\}
  text=${text//\"/\\\"}
  text=${text//$'\n'/\\n}
  text=${text//$'\r'/\\r}

  # The URL (with the token) and the fields go to curl on stdin. -q first: ignore any curlrc.
  out=$(printf 'url = "%s/bot%s/sendMessage"\ndata-urlencode = "chat_id=%s"\ndata-urlencode = "text=%s"\n' \
    "${TELEGRAM_API_BASE:-https://api.telegram.org}" "$token" "$chat" "$text" |
    curl -q -sS --connect-timeout 10 --max-time "${TELEGRAM_MAX_TIME:-15}" -w '\n%{http_code}' -K - 2>/dev/null) || rc=$?
  [ "$rc" -eq 0 ] || { echo "telegram: request failed (curl exit $rc)" >&2; return 1; }
  status=${out##*$'\n'}
  [[ $status == 200 && $out == *'"ok":true'* ]] && return 0
  reason=
  if [[ $out =~ \"description\":\"([^\"]*)\" ]]; then reason=${BASH_REMATCH[1]}; fi
  reason=${reason//"$token"/[redacted]}
  reason=${reason//"$chat"/[redacted]}
  echo "telegram: API error, HTTP $status ${reason:0:200}" >&2
  return 1
}

# TRANSITION: remove this function and its branch below once direct sending is proven (README "Telegram alerts").
via_hermes() {
  # ponytail: 60s cap; a swapping host can hang docker exec.
  printf '%s\n' "$body" | timeout 60 docker exec -i -u hermes "${HERMES_CONTAINER:-hermes-gateway}" \
    hermes -p "${HERMES_PROFILE:-orchestrator}" send --to "${HERMES_TARGET:-telegram}" -s "$subject" -f - >/dev/null
}

if bot_api; then
  echo "sent via Telegram Bot API"
elif via_hermes; then
  echo "telegram: delivered through the Hermes fallback, not the Bot API" >&2
else
  echo "telegram: message NOT delivered (Bot API and Hermes fallback both failed)" >&2
  exit 1
fi

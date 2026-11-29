#!/usr/bin/env bash
# sensa_mcp.sh — use the Sensa Market MCP server from a machine with no browser.
#
# The server (https://mcp.sensamarket.com/mcp) signs clients in with OAuth: an
# authorization code with PKCE, after registering the client on the fly. Claude
# and other desktop apps do that by opening a browser on the same machine and
# catching the redirect on localhost. A Raspberry Pi has no browser, and the
# server offers no device-code sign-in, so this script splits the two halves:
#
#   1. it prints a sign-in link; open it on ANY device (phone, PC), sign in to
#      Sensa Market and approve;
#   2. the browser is then sent to http://127.0.0.1:8765/callback?code=..., which
#      fails to load there ("can't reach this page"). That is expected. Copy the
#      whole address from the address bar and paste it back here;
#   3. the script trades the code for an access token and keeps it in a folder
#      only this user can read.
#
# After that, `tools` lists what the server offers and `call` runs one tool, with
# no browser and no model involved.
#
#   sensa_mcp.sh login                 sign in (again whenever the token expires)
#   sensa_mcp.sh status                is there a token, and when does it expire
#   sensa_mcp.sh tools                 list the server's tools (raw JSON)
#   sensa_mcp.sh call NAME ['{"k":"v"}']   call one tool with JSON arguments
#   sensa_mcp.sh probe                 sample the quote and chain tools, trimmed, into ~/sensa-probe.txt
#   sensa_mcp.sh logout                revoke and delete the token
#
# Needs bash, curl and openssl. The token is never printed.
set -euo pipefail

BASE="${SENSA_MCP_BASE:-https://mcp.sensamarket.com}"
RESOURCE="$BASE/mcp"
REDIRECT="http://127.0.0.1:8765/callback"
CLIENT_NAME="${SENSA_MCP_CLIENT_NAME:-Portfolio Hedge Desk (Raspberry Pi)}"
PROTOCOL="2025-06-18"

# Beside the trader's other state when that stack is here, so the trader
# container (which mounts trader-state at /state) can read the token later.
if [ -n "${SENSA_MCP_DIR:-}" ]; then
  DIR="$SENSA_MCP_DIR"
elif [ -d "$HOME/portfolio-manager/trader-state" ]; then
  DIR="$HOME/portfolio-manager/trader-state/sensa-mcp"
else
  DIR="$HOME/.config/sensa-mcp"
fi
CLIENT_FILE="$DIR/client.json"
TOKEN_FILE="$DIR/token.json"

die() { echo "sensa_mcp: $*" >&2; exit 1; }

# First string value of a key in a flat JSON object on stdin.
json_str() { tr -d '\n' | sed -n 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'; }
# First numeric value of a key.
json_num() { tr -d '\n' | sed -n 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p'; }

urlencode() {
  local s="$1" out="" c i
  for ((i = 0; i < ${#s}; i++)); do
    c="${s:i:1}"
    case "$c" in
      [a-zA-Z0-9.~_-]) out+="$c" ;;
      *) out+=$(printf '%%%02X' "'$c") ;;
    esac
  done
  printf '%s' "$out"
}

b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }

# Value of one query parameter in a pasted URL (percent-decoding the few
# characters a code can carry).
query_param() {
  local v
  v=$(printf '%s' "$1" | sed -n 's/.*[?&]'"$2"'=\([^&#]*\).*/\1/p')
  v="${v//+/ }"
  printf '%b' "${v//%/\\x}"
}

register() {
  mkdir -p "$DIR"
  chmod 700 "$DIR"
  if [ -s "$CLIENT_FILE" ] && [ -n "$(json_str client_id < "$CLIENT_FILE")" ]; then return; fi
  local body resp
  body=$(printf '{"client_name":"%s","redirect_uris":["%s"],"grant_types":["authorization_code"],"response_types":["code"],"token_endpoint_auth_method":"none","scope":"sensamarket"}' "$CLIENT_NAME" "$REDIRECT")
  resp=$(curl -sS -m 30 -X POST "$BASE/oauth/register" -H "Content-Type: application/json" -d "$body") || die "could not reach $BASE to register"
  [ -n "$(printf '%s' "$resp" | json_str client_id)" ] || die "registration was refused: $resp"
  (umask 077; printf '%s\n' "$resp" > "$CLIENT_FILE")
}

cmd_login() {
  register
  local client_id verifier challenge state url pasted code got_state err resp token expires now
  client_id=$(json_str client_id < "$CLIENT_FILE")
  verifier=$(openssl rand 48 | b64url)
  challenge=$(printf '%s' "$verifier" | openssl dgst -sha256 -binary | b64url)
  state=$(openssl rand 16 | b64url)
  url="$BASE/oauth/authorize?response_type=code&client_id=$(urlencode "$client_id")&redirect_uri=$(urlencode "$REDIRECT")&scope=sensamarket&state=$state&code_challenge=$challenge&code_challenge_method=S256&resource=$(urlencode "$RESOURCE")"

  cat <<EOF

1. Open this link on any device and sign in to Sensa Market, then approve:

$url

2. The browser will then try to open an address starting with
   $REDIRECT
   and show an error page. That is expected: nothing is listening there.

3. Copy the WHOLE address from the browser's address bar and paste it here.

EOF
  printf 'Pasted address: '
  IFS= read -r pasted || die "nothing was pasted"
  err=$(query_param "$pasted" error)
  [ -z "$err" ] || die "sign-in was not approved ($err)"
  code=$(query_param "$pasted" code)
  got_state=$(query_param "$pasted" state)
  [ -n "$code" ] || die "that address has no code in it; paste the full address the browser ended on"
  [ "$got_state" = "$state" ] || die "that address belongs to a different sign-in attempt; run login again and use the new link"

  resp=$(curl -sS -m 30 -X POST "$BASE/oauth/token" \
    --data-urlencode "grant_type=authorization_code" \
    --data-urlencode "code=$code" \
    --data-urlencode "redirect_uri=$REDIRECT" \
    --data-urlencode "client_id=$client_id" \
    --data-urlencode "code_verifier=$verifier" \
    --data-urlencode "resource=$RESOURCE") || die "could not reach $BASE for the token"
  token=$(printf '%s' "$resp" | json_str access_token)
  if [ -z "$token" ]; then
    die "the server did not issue a token: $(printf '%s' "$resp" | json_str error_description)$(printf '%s' "$resp" | json_str error)"
  fi
  expires=$(printf '%s' "$resp" | json_num expires_in)
  now=$(date +%s)
  (umask 077; printf '{"saved_at":%s,"expires_at":%s,"response":%s}\n' "$now" "$([ -n "$expires" ] && echo $((now + expires)) || echo 0)" "$resp" > "$TOKEN_FILE")
  echo
  echo "Signed in. Token saved in $DIR (readable by $(id -un) only)."
  cmd_status
}

cmd_status() {
  [ -s "$TOKEN_FILE" ] || die "not signed in; run: $0 login"
  local exp now refresh
  exp=$(json_num expires_at < "$TOKEN_FILE")
  now=$(date +%s)
  refresh=$(json_str refresh_token < "$TOKEN_FILE")
  if [ -z "$exp" ] || [ "$exp" = "0" ]; then
    echo "Token on file. The server gave no expiry."
  elif [ "$exp" -le "$now" ]; then
    echo "Token EXPIRED $(( (now - exp) / 3600 )) hours ago. Run: $0 login"
  else
    echo "Token good for another $(( (exp - now) / 3600 )) hours ($(( (exp - now) / 86400 )) days)."
  fi
  if [ -n "$refresh" ]; then
    echo "The server also issued a refresh token."
  else
    echo "No refresh token was issued: when this one expires, sign in again with login."
  fi
}

access_token() {
  [ -s "$TOKEN_FILE" ] || die "not signed in; run: $0 login"
  json_str access_token < "$TOKEN_FILE"
}

# One JSON-RPC POST to the MCP endpoint. Prints the response body, with the
# event-stream framing removed when the server streams its answer.
SESSION=""
rpc() {
  local token hdr body
  token=$(access_token)
  hdr=$(mktemp)
  body=$(curl -sS -m 60 -D "$hdr" -X POST "$RESOURCE" \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -H "MCP-Protocol-Version: $PROTOCOL" \
    ${SESSION:+-H "Mcp-Session-Id: $SESSION"} \
    -d "$1") || { rm -f "$hdr"; die "could not reach $RESOURCE"; }
  if head -1 "$hdr" | grep -q ' 401'; then rm -f "$hdr"; die "the server refused the token (expired or revoked); run: $0 login"; fi
  if [ -z "$SESSION" ]; then
    SESSION=$(tr -d '\r' < "$hdr" | sed -n 's/^[Mm][Cc][Pp]-[Ss]ession-[Ii]d:[[:space:]]*//p' | head -1)
  fi
  rm -f "$hdr"
  if printf '%s' "$body" | grep -q '^data:'; then
    printf '%s\n' "$body" | sed -n 's/^data:[[:space:]]*//p'
  else
    printf '%s\n' "$body"
  fi
}

open_session() {
  # rpc sets SESSION, so it must run in this shell, not in a $(...) subshell.
  local out
  out=$(mktemp)
  rpc '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"'"$PROTOCOL"'","capabilities":{},"clientInfo":{"name":"portfolio-hedge-desk","version":"0.1"}}}' > "$out"
  if ! grep -q '"result"' "$out"; then cat "$out" >&2; rm -f "$out"; die "the server did not open a session"; fi
  rm -f "$out"
  rpc '{"jsonrpc":"2.0","method":"notifications/initialized"}' > /dev/null
}

pretty() {
  if command -v python3 > /dev/null 2>&1; then python3 -m json.tool 2> /dev/null || cat; else cat; fi
}

cmd_tools() {
  open_session
  rpc '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | pretty
}

cmd_call() {
  local name="${1:-}" args="${2:-{\}}"
  [ -n "$name" ] || die "usage: $0 call NAME ['{\"key\":\"value\"}']"
  open_session
  rpc '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"'"$name"'","arguments":'"$args"'}}' | pretty
}

# Third Friday of a month given as YYYY-MM (the standard monthly expiration).
third_friday() {
  local dow
  dow=$(date -d "$1-01" +%u) # 1 Mon … 7 Sun
  date -d "$1-01 +$(( (5 - dow + 7) % 7 + 14 )) days" +%F
}
days_until() { echo $(( ($(date -d "$1" +%s) - $(date -d "$(date +%F)" +%s)) / 86400 )); }
# First monthly expiration at least $1 days out.
monthly_exp() {
  local i exp
  for i in 0 1 2 3 4 5; do
    exp=$(third_friday "$(date -d "$(date +%Y-%m-01) +$i month" +%Y-%m)")
    if [ "$(days_until "$exp")" -ge "$1" ]; then echo "$exp"; return; fi
  done
}
# First monthly VIX expiration at least $1 days out: the Wednesday 30 days
# before the third Friday of the month after.
vix_exp() {
  local i exp
  for i in 1 2 3 4 5 6; do
    exp=$(date -d "$(third_friday "$(date -d "$(date +%Y-%m-01) +$i month" +%Y-%m)") -30 days" +%F)
    if [ "$(days_until "$exp")" -ge "$1" ]; then echo "$exp"; return; fi
  done
}

# One sample call, trimmed, so the shape of the answer can be read without
# scrolling through a whole chain.
sample() {
  local title="$1" name="$2" args="$3" lines="${4:-60}" out
  echo
  echo "=== $title"
  echo "    $name $args"
  out=$(rpc '{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"'"$name"'","arguments":'"$args"'}}' | pretty) || out="(the call failed)"
  printf '%s\n' "$out" | sed -n "1,${lines}p"
  [ "$(printf '%s\n' "$out" | wc -l)" -le "$lines" ] || echo "    … trimmed at $lines lines"
}

# A handful of calls that show what the server returns for the things the hedge
# desk needs: index levels, VIX futures (if it has them), and put/call chains.
cmd_probe() {
  local file="$HOME/sensa-probe.txt" fund vix
  fund=$(monthly_exp 40)
  vix=$(vix_exp 21)
  {
    echo "sensa_mcp probe, $(date -u +%FT%TZ)"
    cmd_status
    open_session
    sample "Index and fund quotes" get_live_quotes '{"symbols":["VIX","VXN","VIX3M","VIX9D","QQQ","SMH"]}' 90
    sample "VIX futures, three guesses at the symbol" get_live_quotes '{"symbols":["/VX","VX1!","/VXZ26"]}' 40
    sample "QQQ expirations" get_option_expirations '{"underlying":"QQQ","withSettlementTime":false}' 40
    sample "QQQ chain, $fund" get_option_chain '{"underlying":"QQQ","expirations":["'"$fund"'"]}' 90
    sample "VIX expirations" get_option_expirations '{"underlying":"VIX","withSettlementTime":false}' 40
    sample "VIX chain, $vix" get_option_chain '{"underlying":"VIX","expirations":["'"$vix"'"]}' 90
  } 2>&1 | tee "$file"
  echo
  echo "Saved to $file"
}

cmd_logout() {
  if [ -s "$TOKEN_FILE" ] && [ -s "$CLIENT_FILE" ]; then
    curl -sS -m 30 -o /dev/null -X POST "$BASE/oauth/revoke" \
      --data-urlencode "token=$(json_str access_token < "$TOKEN_FILE")" \
      --data-urlencode "client_id=$(json_str client_id < "$CLIENT_FILE")" || true
  fi
  rm -f "$TOKEN_FILE"
  echo "Signed out. The token is deleted."
}

case "${1:-}" in
  login) cmd_login ;;
  status) cmd_status ;;
  tools) cmd_tools ;;
  call) shift; cmd_call "$@" ;;
  probe) cmd_probe ;;
  logout) cmd_logout ;;
  *) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac

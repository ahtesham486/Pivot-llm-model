#!/usr/bin/env bash
set -u

# End-to-end Stage 0-3 smoke/timing flow. OAuth approval is manual:
# open /api/v1/auth/connect's authorization_url, then pass the returned session id.

BASE="${BASE:-https://pivot-api.duckdns.org}"
SESSION_ID="${SESSION_ID:-}"
if [ -z "$SESSION_ID" ]; then
  read -rp "OAuth session_id paste karo: " SESSION_ID
fi

RUN_DIR="${TMPDIR:-/tmp}/pivot-flow-$(date +%s)"
mkdir -p "$RUN_DIR"

now_ms() { date +%s%3N; }
json_value() {
  KEY="$1"
  printf '%s' "$2" | python3 -c "import json,sys
try:
    print(json.load(sys.stdin).get('$KEY',''))
except Exception:
    print('')"
}
show_time() {
  ms=$(( $3 - $2 ))
  printf '%s | %s ms | %.3f seconds | %.3f minutes\n' "$1" "$ms" "$(awk "BEGIN{print $ms/1000}")" "$(awk "BEGIN{print $ms/60000}")"
}

echo "===== PIVOT FULL FLOW TIMING ====="

START=$(now_ms)
CLAIM=$(curl -fsS "$BASE/api/v1/auth/session/$SESSION_ID") || { echo "OAuth session claim failed"; exit 1; }
TOKEN=$(json_value access_token "$CLAIM")
END=$(now_ms); show_time "OAuth session claim" "$START" "$END"
[ -n "$TOKEN" ] || { echo "$CLAIM"; exit 1; }

get_api() {
  name="$1"; url="$2"; start=$(now_ms)
  body=$(curl -fsS "$url" -H "Authorization: Bearer $TOKEN")
  end=$(now_ms); show_time "$name" "$start" "$end"; echo "$body" | head -c 250; echo
}

put_questionnaire() {
  start=$(now_ms)
  body=$(curl -fsS -X PUT "$BASE/api/v1/questionnaire" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"niche":"Online earning and freelancing","category":"Education","target_audience":{"age":"18-40","gender":"All","location":"Pakistan","language":"Roman Urdu"},"goals":["followers","leads"],"monetization_status":"Affiliate and educational income","posts_per_week":5,"tone":"Friendly, practical and trustworthy","camera_boundaries":"Face and screen recording allowed","cta_preference":"follow"}')
  end=$(now_ms); show_time "Questionnaire save" "$start" "$end"; echo "$body" | head -c 250; echo
}

async_post() {
  name="$1"; url="$2"; shift 2; start=$(now_ms)
  create=$(curl -fsS -X POST "$url" -H "Authorization: Bearer $TOKEN" "$@") || { echo "$name queue request failed"; return 1; }
  job=$(json_value job_id "$create")
  echo "$name queued: $job"
  [ -n "$job" ] || { echo "$create"; return 1; }
  while :; do
    result=$(curl -fsS "$BASE/api/v1/analysis/$job" -H "Authorization: Bearer $TOKEN") || result='{}'
    status=$(json_value status "$result")
    case "$status" in
      completed|failed|cancelled) end=$(now_ms); show_time "$name ($status)" "$start" "$end"; printf '%s' "$result" > "$RUN_DIR/$name.json"; echo "$result" | head -c 500; echo; LAST_RESULT="$result"; return 0;;
    esac
    sleep 2
  done
}

get_api "Instagram account" "$BASE/api/v1/instagram/account"
get_api "Questionnaire read" "$BASE/api/v1/questionnaire"
put_questionnaire

async_post "instagram_sync" "$BASE/api/v1/instagram/sync" \
  -H "Content-Type: application/json" -H "Idempotency-Key: flow-sync-$(date +%s)" -d '{}'
get_api "Instagram sync status" "$BASE/api/v1/instagram/sync"

async_post "suggest" "$BASE/api/v1/influencers/suggest" \
  -H "Idempotency-Key: flow-suggest-$(date +%s)"
SUGGESTED=$(python3 -c 'import json,sys
try:
 d=json.load(sys.stdin); a=d.get("result",{}).get("analysis",{}); s=a.get("suggestions",[]); print(s[0].get("username","") if s else "")
except Exception: print("")' <<< "$LAST_RESULT")
if [ -n "$SUGGESTED" ]; then
  echo "Suggested leader: $SUGGESTED"
  async_post "influencer_add" "$BASE/api/v1/influencers" \
    -H "Content-Type: application/json" -d "{\"username\":\"$SUGGESTED\"}"
fi

INFLUENCER_ID="${INFLUENCER_ID:-}"
LIST=$(curl -fsS "$BASE/api/v1/influencers" -H "Authorization: Bearer $TOKEN")
if [ -z "$INFLUENCER_ID" ] && [ -n "$SUGGESTED" ]; then
  INFLUENCER_ID=$(python3 -c 'import json,sys
try:
 u=sys.argv[1]; rows=json.load(sys.stdin); print(next((r["id"] for r in rows if r.get("username")==u),""))
except Exception: print("")' "$SUGGESTED" <<< "$LIST")
fi
if [ -n "$INFLUENCER_ID" ]; then
  async_post "influencer_analysis" "$BASE/api/v1/influencers/$INFLUENCER_ID/analyze" \
    -H "Content-Type: application/json" -d '{"force_refresh":true}'
fi

get_api "Creator DNA" "$BASE/api/v1/creator/dna"
async_post "daily3" "$BASE/api/v1/daily3/generate" \
  -H "Content-Type: application/json" -H "Idempotency-Key: flow-daily3-$(date +%s)" -d '{}'
get_api "Daily 3 result" "$BASE/api/v1/daily3"

echo "===== FLOW COMPLETE; raw job results: $RUN_DIR ====="

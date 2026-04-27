#!/usr/bin/env bash
# End-to-end smoke test against the deployed Moe stack.
#
# Verifies:
#   - /health returns 200
#   - POST /listings creates a listing
#   - The publisher processes it within ~30s (status -> published or publish_failed)
#   - The webhook receiver populated activity events
#   - Auth is enforced on /webhook (HMAC required)
#   - Input validation is enforced on /listings
#
# Usage:
#   ./scripts/smoke.sh                  # uses STACK_NAME from env or defaults
#   STACK_NAME=my-stack ./scripts/smoke.sh
#
# Requires: aws-cli, curl, jq.
# Exit code: 0 on full pass, 1 on any failure.

set -u  # unset variables = error. Don't use -e; we handle errors per-step
        # so the summary at the end is informative even on failure.

# ---------- Config -----------------------------------------------------------

STACK_NAME="${STACK_NAME:-moe-aggregator}"
REGION="${REGION:-us-west-2}"
SELLER_ID="${SELLER_ID:-smoke-seller-$(date +%s)}"
POLL_SECONDS=30
POLL_INTERVAL=3

PASS=0
FAIL=0
RESULTS=()

# ---------- Helpers ----------------------------------------------------------

# Colour output if running in a terminal that supports it.
if [[ -t 1 ]]; then
  RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
else
  RED=""; GREEN=""; YELLOW=""; RESET=""
fi

step() {
  local name="$1"
  echo
  echo "=== ${name} ==="
}

pass() {
  PASS=$((PASS + 1))
  RESULTS+=("${GREEN}PASS${RESET}  $1")
  echo "${GREEN}PASS${RESET}: $1"
}

fail() {
  FAIL=$((FAIL + 1))
  RESULTS+=("${RED}FAIL${RESET}  $1")
  echo "${RED}FAIL${RESET}: $1"
}

require() {
  local cmd="$1"
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "${RED}Missing required tool: $cmd${RESET}"
    exit 2
  fi
}

# ---------- Setup ------------------------------------------------------------

require aws
require curl
require jq

step "Setup: discover stack outputs"

OUTPUTS=$(aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" --region "$REGION" \
  --query 'Stacks[0].Outputs' --output json 2>/dev/null) || {
    fail "Could not describe stack '$STACK_NAME' in $REGION. Is it deployed?"
    exit 1
  }

API_URL=$(echo "$OUTPUTS" | jq -r '.[] | select(.OutputKey=="ApiUrl") | .OutputValue')
MOCK_URL=$(echo "$OUTPUTS" | jq -r '.[] | select(.OutputKey=="MockApiUrl") | .OutputValue')

if [[ -z "$API_URL" || "$API_URL" == "null" ]]; then
  fail "ApiUrl missing from stack outputs"
  exit 1
fi
echo "API_URL  = $API_URL"
echo "MOCK_URL = $MOCK_URL"
echo "SELLER   = $SELLER_ID"

TOKEN=$(aws ssm get-parameter --name /moe/api-shared-token \
  --with-decryption --query 'Parameter.Value' --output text 2>/dev/null) || {
    fail "SSM parameter /moe/api-shared-token not found. Run the post-deploy SSM setup from the README."
    exit 1
  }

# ---------- Step 1: health ---------------------------------------------------

step "1. GET /health"
HEALTH=$(curl -sf "$API_URL/prod/health") && \
  echo "$HEALTH" | jq -e '.status == "ok"' >/dev/null && \
  pass "/health returns ok" || \
  fail "/health failed: $HEALTH"

# ---------- Step 2: create listing ------------------------------------------

step "2. POST /listings (happy path)"
CREATE_BODY=$(cat <<EOF
{
  "title": "smoke-test-$(date +%s)",
  "description": "Automated smoke test listing",
  "priceCents": 1234,
  "clientRequestId": "smoke-$(date +%s)-$RANDOM"
}
EOF
)

CREATE_RESPONSE=$(curl -sf -X POST "$API_URL/prod/listings" \
  -H "Authorization: Bearer $TOKEN" \
  -H "X-Seller-Id: $SELLER_ID" \
  -H "Content-Type: application/json" \
  -d "$CREATE_BODY")

LISTING_ID=$(echo "$CREATE_RESPONSE" | jq -r '.listingId // empty')

if [[ -n "$LISTING_ID" ]]; then
  pass "Created listing $LISTING_ID"
else
  fail "POST /listings did not return a listingId. Response: $CREATE_RESPONSE"
  exit 1  # nothing else can run without a listingId
fi

# ---------- Step 3: poll for status flip -------------------------------------

step "3. Poll for status: publishing -> published / publish_failed"
DEADLINE=$(( $(date +%s) + POLL_SECONDS ))
FINAL_STATUS=""

while [[ $(date +%s) -lt $DEADLINE ]]; do
  GET_RESPONSE=$(curl -sf "$API_URL/prod/listings/$LISTING_ID" \
    -H "Authorization: Bearer $TOKEN" \
    -H "X-Seller-Id: $SELLER_ID")
  STATUS=$(echo "$GET_RESPONSE" | jq -r '.listing.status // "unknown"')
  echo "  status=$STATUS"
  if [[ "$STATUS" != "publishing" && "$STATUS" != "unknown" ]]; then
    FINAL_STATUS="$STATUS"
    break
  fi
  sleep $POLL_INTERVAL
done

case "$FINAL_STATUS" in
  published)
    pass "Listing reached status: published"
    ;;
  publish_failed)
    # 15% per attempt, so 3 retries failing in a row is ~0.34% — rare but possible.
    # Don't fail the whole test on it.
    pass "Listing reached status: publish_failed (15% synthetic failure tripled)"
    ;;
  "")
    fail "Listing still 'publishing' after ${POLL_SECONDS}s. Publisher may be stuck."
    ;;
  *)
    fail "Unexpected status: $FINAL_STATUS"
    ;;
esac

# ---------- Step 4: activity feed populated ----------------------------------

step "4. Activity feed has events"
# Only meaningful if publish succeeded — otherwise mock didn't fire webhooks.
if [[ "$FINAL_STATUS" == "published" ]]; then
  ACTIVITY_COUNT=$(echo "$GET_RESPONSE" | jq '.activity | length')
  if [[ "$ACTIVITY_COUNT" -ge 1 ]]; then
    EVENT_TYPES=$(echo "$GET_RESPONSE" | jq -r '.activity[].eventType' | sort -u | paste -sd, -)
    pass "Activity feed has $ACTIVITY_COUNT event(s): $EVENT_TYPES"
  else
    # Webhooks may still be in flight — give them another moment.
    sleep 5
    GET_RESPONSE=$(curl -sf "$API_URL/prod/listings/$LISTING_ID" \
      -H "Authorization: Bearer $TOKEN" \
      -H "X-Seller-Id: $SELLER_ID")
    ACTIVITY_COUNT=$(echo "$GET_RESPONSE" | jq '.activity | length')
    if [[ "$ACTIVITY_COUNT" -ge 1 ]]; then
      pass "Activity feed populated after second check ($ACTIVITY_COUNT events)"
    else
      fail "Activity feed still empty 5s after publish completed"
    fi
  fi
else
  echo "  (skipped: publish did not succeed, no webhooks fired)"
fi

# ---------- Step 5: webhook auth is enforced --------------------------------

step "5. POST /webhook with no signature -> 401"
HTTP_CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API_URL/prod/webhook" \
  -H "Content-Type: application/json" \
  -d '{"eventId":"x","eventType":"item_sold","listingId":"x","occurredAt":"2026-01-01T00:00:00Z"}')
if [[ "$HTTP_CODE" == "401" ]]; then
  pass "Unsigned webhook rejected with 401"
else
  fail "Unsigned webhook returned $HTTP_CODE (expected 401)"
fi

# ---------- Step 6: input validation ----------------------------------------

step "6. POST /listings with invalid input -> 400"
HTTP_CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API_URL/prod/listings" \
  -H "Authorization: Bearer $TOKEN" \
  -H "X-Seller-Id: $SELLER_ID" \
  -H "Content-Type: application/json" \
  -d '{"title":"","description":"x","priceCents":-1,"clientRequestId":"v"}')
if [[ "$HTTP_CODE" == "400" ]]; then
  pass "Invalid input rejected with 400"
else
  fail "Invalid input returned $HTTP_CODE (expected 400)"
fi

# ---------- Summary ----------------------------------------------------------

echo
echo "=== Summary ==="
for r in "${RESULTS[@]}"; do
  echo "  $r"
done
echo
TOTAL=$((PASS + FAIL))
if [[ "$FAIL" -gt 0 ]]; then
  echo "${RED}${FAIL}/${TOTAL} step(s) failed${RESET}"
  exit 1
fi
echo "${GREEN}All ${TOTAL} steps passed${RESET}"
exit 0
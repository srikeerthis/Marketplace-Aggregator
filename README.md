# Moe — Marketplace Aggregator Prototype

A serverless prototype that lets a seller create a listing, "publishes" it to a mocked third-party marketplace, and aggregates inbound events (sales, comments) back into a per-listing activity feed.

Built on AWS with SAM. Single-command deploy and teardown. See [`APPROACH.md`](./APPROACH.md) for architecture rationale, safety story, cost analysis, and what was intentionally cut.

## Architecture (one-paragraph summary)

`POST /listings` writes to DynamoDB and enqueues to SQS. A `PublishToMarketplaceFunction` Lambda consumes the queue and HTTPs the mock marketplace. The mock has a 15% synthetic failure rate (exercises retry path), is idempotent on `externalListingId`, and asynchronously fires `item_sold` and `new_comment` webhooks back. A `WebhookReceiverFunction` verifies HMAC signatures, rejects replays older than 5 minutes, and writes events to the Activity table with conditional dedupe. The frontend (S3 + CloudFront) polls every 5s for status and activity updates. Diagram and service rationale in [`APPROACH.md`](./APPROACH.md).

## Prerequisites

| Tool | Version | Notes |
|---|---|---|
| AWS CLI | v2 | Configured with a profile that has CloudFormation/Lambda/IAM/DynamoDB/SQS/S3/CloudFront permissions (`AdministratorAccess` if a personal sandbox account) |
| AWS SAM CLI | ≥ 1.100 | `sam --version` |
| Python | 3.12 | Matches the Lambda runtime |
| Make | any | For `make deploy` / `make teardown` |
| `curl`, `jq` | any | For smoke testing |

## Deploy

From a clean clone:

```bash
# First time — interactive, walks through region/stack name
sam deploy --guided

# Subsequent deploys
make deploy
```

`make deploy` runs `sam build`, `sam deploy`, then syncs `frontend/` to S3 and invalidates the CloudFront cache.

The `--guided` step writes `samconfig.toml` to the repo root so subsequent deploys don't need parameters. It's committed to the repo (config, not secrets).

**First deploy takes ~10–15 minutes** because of CloudFront distribution provisioning. Subsequent deploys take ~2–3 minutes.

### One-time post-deploy: create the SSM secrets

The stack reads two secrets from SSM Parameter Store. They aren't created by SAM (deliberately — secrets shouldn't be in the template). Run once per environment:

```bash
# Generate and store the shared bearer token (used by the frontend)
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
aws ssm put-parameter --name /moe/api-shared-token --type SecureString --value "$TOKEN"
echo "Bearer token: $TOKEN"   # save this for the frontend Settings panel

# Generate and store the webhook HMAC secret
HMAC=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
aws ssm put-parameter --name /moe/webhook-hmac-secret --type SecureString --value "$HMAC"
```

After this, retrieve URLs and the token:

```bash
aws cloudformation describe-stacks --stack-name moe-aggregator \
  --query 'Stacks[0].Outputs' --output table
```

You'll get four outputs: `ApiUrl`, `MockApiUrl`, `FrontendUrl`, `FrontendBucketName`.

## Using the deployed app

Open `FrontendUrl` in a browser. Click ⚙ Settings (top right) and enter:

| Field | Value |
|---|---|
| API Base URL | `<ApiUrl>/prod` (note the `/prod` stage suffix) |
| Bearer Token | from the SSM put above |
| Seller ID | any string, e.g. `seller-test-1` |

Save. Use the form to create a listing. Within ~10 seconds the badge turns from yellow `publishing` to green `published`, and the activity feed populates with one comment and one sale event. The 15% synthetic failure rate means about 1 in 7 listings will retry (visible in CloudWatch logs); persistent failures land in the DLQ after 3 retries.

## Triggering the mock events

Webhooks fire automatically every time the publisher hits the mock successfully. To trigger more events on demand, you can hit the mock directly:

```bash
MOCK_URL=$(aws cloudformation describe-stacks --stack-name moe-aggregator \
  --query 'Stacks[0].Outputs[?OutputKey==`MockApiUrl`].OutputValue' --output text)

curl -X POST "$MOCK_URL/prod/publish" \
  -H "Content-Type: application/json" \
  -d '{"externalListingId":"<an-existing-listingId>","listingId":"<an-existing-listingId>","title":"Manual"}'
```

This will fire `new_comment` and `item_sold` webhooks back at the receiver, which appear in that listing's activity feed.

To force every publish to fail (and exercise the DLQ + alarm), temporarily set the mock's failure rate to 100%:

```bash
FUNC=$(aws lambda list-functions --query 'Functions[?contains(FunctionName, `MockMarketplace`)].FunctionName' --output text)
aws lambda update-function-configuration --function-name "$FUNC" \
  --environment "Variables={WEBHOOK_HMAC_SSM_PARAM=/moe/webhook-hmac-secret,WEBHOOK_URL=<your-webhook-url>,FAILURE_RATE=1.0}"
```

Restore by re-deploying or setting `FAILURE_RATE=0.15`.

## Smoke test

A single script that posts a listing, polls until it's published, and asserts the activity feed populates:

```bash
./scripts/smoke.sh
```

Exits 0 if the full pipeline works end-to-end. Useful to run after any deploy.

## Environment variables (Lambdas)

Set automatically by SAM from the template — listed here for reference:

| Variable | Used by | Source |
|---|---|---|
| `LISTINGS_TABLE` | All listing handlers | `!Ref ListingsTable` |
| `ACTIVITY_TABLE` | Webhook receiver, get_listing | `!Ref ActivityTable` |
| `PUBLISH_QUEUE_URL` | CreateListingFunction | `!Ref PublishQueue` |
| `MOCK_MARKETPLACE_URL` | PublishToMarketplaceFunction | `!Sub ...${MockApi}...` |
| `WEBHOOK_URL` | MockMarketplaceFunction | `!Sub ...${HttpApi}...` |
| `API_TOKEN_SSM_PARAM` | Auth-checking handlers | `/moe/api-shared-token` |
| `WEBHOOK_HMAC_SSM_PARAM` | Mock + webhook receiver | `/moe/webhook-hmac-secret` |
| `FAILURE_RATE` | MockMarketplaceFunction | `0.15` (15%) |

No secrets in env vars — secrets are SSM SecureString parameters fetched at cold start.

## Teardown

```bash
make teardown
```

Deletes the entire CloudFormation stack — every Lambda, queue, table, the S3 bucket, and the CloudFront distribution. Takes ~5–10 minutes (CloudFront distribution deletion is the slow part).

**Two things `make teardown` does NOT delete** (and why):

1. **The two SSM SecureString parameters** (`/moe/api-shared-token`, `/moe/webhook-hmac-secret`). Deliberate — they were created out-of-band and the stack has no permission to delete them. Free to leave; cost $0/mo. Delete with: `aws ssm delete-parameters --names /moe/api-shared-token /moe/webhook-hmac-secret`
2. **The SAM-managed deploy bucket** (`aws-sam-cli-managed-default-...`). Created by `sam deploy --guided` for storing build artifacts. Persists across stacks. Costs cents/month. Delete only if you're done with SAM in this account: `aws s3 rb s3://aws-sam-cli-managed-default-... --force`

After `make teardown`, verify with:
```bash
aws cloudformation describe-stacks --stack-name moe-aggregator
# Should return: Stack with id moe-aggregator does not exist
```

## Cost

Idle cost: **$0/day** (everything is pay-per-request).

At the brief's target volume of 10 sellers / 1k listings / 10k events per month, the bill is **~$0.30–$1/month**. Detailed breakdown in [`APPROACH.md`](./APPROACH.md).

The first cost wall is CloudWatch Logs at ~$0.50/GB ingest. Mitigations baked in: 7-day retention, structured single-line JSON, no body logging by default. CloudFront sits behind it as the second-largest line at moderate volume.

## What's intentionally NOT in this prototype

| Cut | Why | Effort to add |
|---|---|---|
| Cognito / real auth | Brief explicitly allows shared bearer token | ~½ day |
| Real eBay OAuth | Brief explicitly out-of-scopes real integrations | ~2 days |
| Multi-marketplace fan-out | Plugin model is in place; adding one is mechanical | ~1 day per marketplace |
| Live activity feed (DynamoDB Stream → WebSocket) | Polling at 5s is sufficient for demo | ~½ day |
| CI/CD pipeline | Brief evaluates the deployed artifact, not the pipeline | ~½ day |
| `MARKETPLACE_ACCOUNT_DELETION` endpoint | Required for real eBay; prototype uses HMAC mock | trivial — a new route on the receiver |

Each is flagged in `APPROACH.md` under "What I'd build next."

## Project structure

```
.
├── APPROACH.md            # architectural write-up
├── README.md              # this file
├── Makefile               # make deploy / teardown / logs / upload-frontend
├── template.yaml          # SAM/CloudFormation — the source of truth for all AWS resources
├── samconfig.toml         # SAM deploy config (committed; not secret)
├── .envrc.example         # template for local env vars (the real .envrc is gitignored)
├── frontend/
│   ├── index.html         # plain HTML + Tailwind CDN
│   └── app.js             # vanilla JS, no build step
├── scripts/
│   └── smoke.sh           # end-to-end smoke test
├── src/
│   ├── handlers/          # Lambda handlers, one per file
│   │   ├── create_listing.py
│   │   ├── list_listings.py
│   │   ├── get_listing.py
│   │   ├── publish_to_marketplace.py
│   │   ├── webhook_receiver.py
│   │   ├── mock_marketplace.py
│   │   └── health.py
│   └── lib/               # shared utilities
│       ├── auth.py        # bearer token verification
│       ├── ddb.py         # DynamoDB client + table helpers
│       ├── errors.py      # AppError hierarchy
│       ├── handler.py     # @lambda_handler decorator
│       └── responses.py   # CORS + Lambda-proxy response shaping
└── tests/                 # (placeholder — smoke test currently lives in scripts/)
```

## Troubleshooting

**`NetworkError` in the browser when creating a listing**
CloudFront cached a stale CORS preflight. Hard refresh (Ctrl-Shift-R). If that doesn't work, check that the API Base URL in Settings ends in `/prod`.

**Listing stuck on `publishing` status forever**
Publisher hasn't run. Check `sam logs --stack-name moe-aggregator -n PublishToMarketplaceFunction --tail` for errors. Most common cause: SSM parameter doesn't exist (you skipped the post-deploy step).

**`publish_failed` status on every listing**
The mock URL is wrong, or the route doesn't exist. Verify with: `aws apigatewayv2 get-routes --api-id <mock-api-id>` — should show `POST /publish`.

**`make teardown` fails because the S3 bucket isn't empty**
CloudFormation refuses to delete a non-empty bucket. Empty it first: `aws s3 rm s3://<bucket-name> --recursive` then re-run `make teardown`.
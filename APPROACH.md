# Moe — Marketplace Aggregator Prototype · Approach

## Approach summary

**API-driven, message-based pipeline.** Each marketplace sits behind a `publish(listing)` interface; listings fan out through SQS so a slow or flaky third party can't back up the user-facing API; every inbound event writes to a per-listing activity feed in DynamoDB. This is the right shape now because the hard problems are classical distributed-systems problems (retries, idempotency, backpressure) and not judgment problems. An agentic layer (an LLM drafting buyer replies, a repricing agent watching the feed) is the correct next step _on top of_ this pipeline — it would be strictly worse _instead of_ it.

## Architecture

```
┌──────────────┐        ┌─────────────────┐
│  CloudFront  │───────▶│   S3 (static)   │   index.html + app.js (Tailwind CDN)
└──────┬───────┘        └─────────────────┘
       │ HTTPS · Authorization: Bearer <shared-token>
       ▼
┌─────────────────────────────────────────────────┐
│  API Gateway — HTTP API (regional)              │
└──┬──────────────┬──────────────────┬────────────┘
   │              │                  │
   ▼              ▼                  ▼
┌──────────┐  ┌──────────┐  ┌──────────────────────┐
│ Create   │  │ List/Get │  │ WebhookReceiver      │
│ Listing  │  │ Listings │  │ (HMAC verify,        │
│ Lambda   │  │ Lambda   │  │  replay window 5 min)│
└────┬─────┘  └────┬─────┘  └──────────┬───────────┘
     │ PutItem     │ Query             │ PutItem
     │ (cond.)     │                   │
     ▼             ▼                   ▼
┌─────────────────────────┐      ┌────────────────────────────┐
│ DynamoDB · Listings     │      │ DynamoDB · Activity        │
│ PK listingId            │      │ PK listingId               │
│ GSI sellerId-index      │      │ SK eventTs#eventId (dedupe)│
└─────────────────────────┘      └────────────────────────────┘
     │ SendMessage (MessageDeduplicationId = listingId)
     ▼
┌───────────────────────────┐  after 3 receives  ┌─────────────┐
│ SQS · publish-queue       │───────────────────▶│ publish-dlq │
└──────────┬────────────────┘                    └─────────────┘
           │ Event source (batchSize=1, maxConcurrency=10)
           ▼
┌──────────────────────────┐
│ PublishToMarketplace     │
│ Lambda                   │
└──────────┬───────────────┘
           │ HTTPS + HMAC-SHA256 signature
           ▼
┌──────────────────────────┐  ~15% synthetic failure (5xx)
│ MockMarketplace Lambda   │  async: 1–4 s processing
│ (separate stack module,  │  emits item_sold + new_comment
│  clean boundary)         │  back to WebhookReceiver (signed)
└──────────────────────────┘

Secrets (SSM Parameter Store, SecureString, KMS/aws-managed):
  /moe/webhook-hmac-secret        — mock↔receiver shared secret
  /moe/api-shared-token           — frontend↔API bearer
```

### Service choices

| Service                                | Why                                                                                                                                              | Rejected                                                                                           |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------- |
| **S3 + CloudFront**                    | Cheapest static hosting, TLS + CDN in one, no idle cost                                                                                          | Amplify Hosting (hides CloudFront, harder to cost)                                                 |
| **API Gateway HTTP API**               | ~70% cheaper than REST API ($1.00 vs $3.50 / M requests), native JWT authorizer path for day-2 auth                                              | REST API (features unused), Function URLs (no throttling per stage)                                |
| **Lambda · Python 3.12 · 256 MB**      | Zero idle cost; matches spiky marketplace traffic; 256 MB is the knee of the price/latency curve for JSON handlers                               | Fargate (idle cost), App Runner (24/7 billed)                                                      |
| **SQS standard + DLQ**                 | Decouples user-facing API from third-party latency; standard (not FIFO) because listing order doesn't matter across sellers; free at this volume | EventBridge (fan-out nice, but pricier and we have one subscriber), Kinesis (overkill < 100 msg/s) |
| **DynamoDB on-demand**                 | Per-request billing, single-digit ms reads, single-table friendly                                                                                | Aurora Serverless v2 (min 0.5 ACU ≈ $43/month idle — fails cost bar)                               |
| **SSM Parameter Store · SecureString** | Free for standard params; sufficient for two static secrets                                                                                      | Secrets Manager ($0.40/secret/month each — right for rotating creds, wasteful here)                |
| **SAM**                                | `sam deploy` / `sam delete` _are_ the one-command deploy/teardown the brief asks for; one YAML file, no runtime framework to explain             | CDK (more power than this needs), Serverless Framework (extra dependency, same result)             |
**Architecture** | arm 64 instead of x86_64 is 20% cheaper  |

## Reference marketplace: eBay

**Why eBay, not Facebook.** Of the three named marketplaces, only eBay has a real public seller API. Facebook Marketplace has no public API for individual sellers — Meta's Commerce Platform is gated to catalog partners, and scraping violates TOS. Picking eBay gives a realistic target to model the mock against; flagging the Facebook gap is itself part of the answer.

**Auth model.** OAuth 2.0 Authorization Code Grant. The seller completes eBay's consent flow once; we receive an **authorization code (valid 299 s)**, exchange it at `https://api.ebay.com/identity/v1/oauth2/token` for an **access token (2 h / 7 200 s)** plus a **refresh token (18 months)**. Subsequent calls exchange the refresh token for a fresh access token. Scopes are chosen up front — adding a scope later forces every seller to re-consent, so we request the full set we expect to need (`sell.inventory`, `sell.account`, `sell.fulfillment`, `commerce.notification`) on day one.

**Rate limits.** Default is **5 000 calls/day at the application-aggregate level** (not per seller) until you pass eBay's Application Growth Check, after which limits typically jump into the low millions/day. Individual endpoints also carry short-window limits (for example, some Fulfillment endpoints cap at 5 000 requests per 5 minutes). Our design tolerates this with a single central concurrency cap (`ReservedConcurrentExecutions=10` on the publisher) and SQS absorbing bursts; a production version would add a per-seller token bucket in DynamoDB and call `getRateLimits` on startup to auto-tune. **Platform notifications do not count against API call limits** — an argument for pushing as much state as possible through webhooks rather than polling.

**Webhook story.** eBay's modern Notification API pushes JSON payloads to a registered URL with an `X-EBAY-SIGNATURE` header. Signatures are **ECDSA** (not HMAC), signed with a key whose ID (`kid`) is embedded in the signature header; the receiver fetches the public key via `getPublicKey`, caches it in an LRU, and verifies. Success = HTTP 204; failure = 412. eBay also requires an **endpoint validation challenge** before it will enable a subscription, and a **mandatory `MARKETPLACE_ACCOUNT_DELETION` endpoint** for GDPR compliance — skip either and the app loses API access. Our mock implements the simpler symmetric-key HMAC-SHA256 pattern (Stripe/GitHub style); the swap to ECDSA is a one-file change in the receiver because signature verification is already isolated behind a `verify_signature(headers, body)` function.

**Known pitfalls.**

1. **Refresh token revocation.** eBay auto-revokes refresh tokens when the seller changes password or their eBay log-in name. The publisher must distinguish "401 access token expired" (refresh once, retry) from "invalid_grant on refresh" (mark seller as needing re-consent, surface in UI).
2. **Business-policies gate.** Listings won't publish without payment/return/fulfillment policies attached to the account. Easy to miss; we pre-check via `getPaymentPolicies` etc. and return a clean error instead of an eBay 400.
3. **Duplicate notifications.** eBay can redeliver the same event; our Activity SK is `eventTs#eventId` so a retry is a no-op conditional write.
4. **Sandbox ≠ production.** Behaviour diverges. Integration tests must be able to target both.

## Safety

**Credential storage.** No secrets in the repo, no secrets in Lambda environment variables at commit time. The two shared secrets live as **SSM SecureString parameters** (`/moe/webhook-hmac-secret`, `/moe/api-shared-token`), encrypted by an AWS-managed KMS key. Each Lambda's IAM policy grants `ssm:GetParameter` on the **exact parameter ARN** (no wildcards), plus `kms:Decrypt` on the managed key. Values are fetched at cold start and cached in a module global. Production eBay refresh tokens would live in Secrets Manager at `/moe/ebay/<sellerId>/refresh-token` (per-tenant, rotatable).

**Multi-tenant isolation.** Every row carries `sellerId`. The Listings table has a GSI `sellerId-index` so `ListListings` queries by `sellerId` instead of scanning. The MVP trusts an `X-Seller-Id` header behind the shared bearer token — explicitly a demo shortcut. The day-2 swap is Cognito + HTTP API JWT authorizer, with `sellerId = event.requestContext.authorizer.jwt.claims.sub`; this is a configuration change, not a code change, because handlers already read `sellerId` from the event, not the body.

**Idempotency of publish.** Three layers, each catches a different class of duplicate:

1. **Client retry.** Frontend generates a UUID `clientRequestId` per submit. `CreateListing` writes it via `ConditionExpression=attribute_not_exists(clientRequestId)`; double-click returns the same 200.
2. **Queue retry.** SQS `MessageDeduplicationId=listingId` drops re-enqueues within the 5-minute dedup window, preventing a Lambda retry storm from causing duplicate marketplace calls.
3. **Third-party retry.** The publisher sends `externalListingId = listingId` to the mock. The mock treats that as its own idempotency key and returns the existing external ID on a repeat — modelling what a real marketplace should do (eBay's `Inventory API` works exactly this way, keyed on `sku`).

**Retry strategy.** SQS redrive policy: 3 receives → DLQ. Publisher classifies errors: network / 5xx → raise (SQS retries with exponential backoff); 4xx validation → log, write a `publish_failed` activity row for the seller to see, and return success (don't retry a malformed listing three times). The DLQ has a CloudWatch alarm on `ApproximateNumberOfMessagesVisible > 0`.

**Abuse resistance.** HTTP API stage throttle: 100 req/s burst, 50 req/s steady. Shared bearer token gates anonymous traffic; per-seller quota would be the next layer (DynamoDB counter with TTL, or usage plans on a REST API if we moved tiers).

## Cost

Target volume: **10 sellers · 1 000 listings · 10 000 events / month**.

| Service              | Usage                                          | Cost                    |
| -------------------- | ---------------------------------------------- | ----------------------- |
| Lambda               | ~35 k invocations, ~50 ms avg @ 256 MB         | < $0.05                 |
| API Gateway HTTP API | ~13 k requests @ $1.00 / M                     | $0.02                   |
| SQS                  | ~12 k messages (free tier 1 M/mo)              | $0.00                   |
| DynamoDB on-demand   | ~15 k writes @ $1.25/M + ~25 k reads @ $0.25/M | $0.03                   |
| S3 + CloudFront      | < 1 GB egress                                  | < $0.10                 |
| CloudWatch Logs      | ~200 MB ingest, 7-day retention                | ~$0.10                  |
| SSM Parameter Store  | 2 standard SecureString params                 | $0.00                   |
| **Total**            |                                                | **~$0.30 – $1 / month** |

**First cost wall: CloudWatch Logs.** At ~100 k events/month with verbose logging, ingestion at $0.50/GB + storage is the single biggest line. Mitigations baked in: 7-day retention, structured single-line JSON logs, no request/response bodies logged by default. Sampling + EMF-only metrics are the next step.

**Second wall, at real scale: DynamoDB on-demand.** Fine up to a few hundred writes/sec. A fan-out event (a marketplace-wide promo hitting thousands of listings in a minute) can spike past that. Migration path: provisioned capacity with auto-scaling — a config change, not a code change.

## What I would cut, what I would build next

**Already cut for the MVP.** Cognito / real auth (shared bearer token instead), per-seller OAuth token vault, polished UI, multi-marketplace fan-out, CI/CD, CloudWatch dashboards, observability beyond one DLQ alarm, image upload pipeline.

**Build next, ordered by impact per day of work:**

1. **Cognito + JWT authorizer.** Shared token is demo-only. Cheap to add, unblocks everything multi-tenant. ~½ day.
2. **Real eBay OAuth + publisher.** Replace the mock with an `EbayPublisher` behind the same SQS consumer; the interface is already shaped for it. Also: implement the mandatory `MARKETPLACE_ACCOUNT_DELETION` endpoint. ~2 days.
3. **Second marketplace (Mercari or Depop).** Proves the plugin model. New Lambda subscribed to the same queue, filtered by `target_marketplaces` in the message. ~1 day per marketplace after the first.
4. **Live activity feed.** DynamoDB Stream → API Gateway WebSocket; kills the polling loop in the UI. ~½ day.
5. **Observability pass.** Alarms on DLQ depth, publish 5xx rate, webhook 4xx rate; one dashboard per environment. ~½ day.
6. **Agentic layer (once the pipeline is solid).** LLM-drafted buyer-reply suggestions on `new_comment` events; a repricing agent that proposes a drop after N days of no views. This is where agents earn their keep — the judgment on top of the feed, not the plumbing of it.

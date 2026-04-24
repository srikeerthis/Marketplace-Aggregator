# Moe Marketplace Aggregator — Prototype

Serverless marketplace-aggregator prototype built on AWS (Lambda, API Gateway, SQS, DynamoDB) and deployed via AWS SAM.

See [`APPROACH.md`](./APPROACH.md) for architecture, safety, and cost decisions.

## Status

🚧 In development. Expanded README coming in the final stage.

## Prerequisites

- AWS CLI configured with a profile pointing at the target account
- SAM CLI ≥ 1.100
- Python 3.12
- Make

## Deploy

```bash
# First time only — walks through region, stack name, etc.
sam deploy --guided

# Subsequent deploys
make deploy
```

## Teardown

```bash
make teardown
```

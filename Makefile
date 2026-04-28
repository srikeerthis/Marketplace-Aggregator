.PHONY: upload-frontend
upload-frontend:
	$(eval BUCKET := $(shell aws cloudformation describe-stacks --stack-name $(STACK_NAME) --region $(REGION) --query 'Stacks[0].Outputs[?OutputKey==`FrontendBucketName`].OutputValue' --output text))
	@echo "Uploading frontend to s3://$(BUCKET)/"
	aws s3 sync frontend/ s3://$(BUCKET)/ --delete --cache-control 'public, max-age=300'
	$(eval DIST_ID := $(shell aws cloudfront list-distributions --query 'DistributionList.Items[?contains(Origins.Items[0].DomainName, `'$(BUCKET)'`)].Id | [0]' --output text))
	@echo "Invalidating CloudFront cache on distribution $(DIST_ID)"
	aws cloudfront create-invalidation --distribution-id $(DIST_ID) --paths '/*' >/dev/null
	@echo "Done. Frontend will be live in ~1-2 minutes."
.PHONY: help build deploy teardown logs validate

STACK_NAME ?= moe-aggregator
REGION ?= us-west-2

help:
	@echo "Common commands:"
	@echo "  make validate  - Lint the SAM template"
	@echo "  make build     - Package Lambda code into .aws-sam/"
	@echo "  make deploy    - Build + deploy to AWS (uses samconfig.toml)"
	@echo "  make teardown  - Delete the entire stack from AWS"
	@echo "  make logs      - Tail CloudWatch logs for the health function"

validate:
	sam validate --lint

build:
	sam build

deploy: build
	sam deploy
	$(MAKE) upload-frontend

teardown:
	@echo "Emptying frontend bucket before stack delete..."
	@BUCKET=$$(aws cloudformation describe-stacks --stack-name $(STACK_NAME) --region $(REGION) --query 'Stacks[0].Outputs[?OutputKey==`FrontendBucketName`].OutputValue' --output text 2>/dev/null); \
	if [ -n "$$BUCKET" ] && [ "$$BUCKET" != "None" ]; then \
	  aws s3 rm s3://$$BUCKET --recursive --quiet || true; \
	  echo "Bucket $$BUCKET emptied"; \
	else \
	  echo "No frontend bucket found (already deleted?)"; \
	fi
	sam delete --stack-name $(STACK_NAME) --region $(REGION) --no-prompts

logs:
	sam logs --stack-name $(STACK_NAME) --region $(REGION) --tail
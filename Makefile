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

teardown:
	sam delete --stack-name $(STACK_NAME) --region $(REGION) --no-prompts

logs:
	sam logs --stack-name $(STACK_NAME) --region $(REGION) --tail
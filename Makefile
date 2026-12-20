PROFILE ?= claimcouncil
export AWS_PROFILE := $(PROFILE)
export AWS_REGION ?= us-east-1
export JSII_SILENCE_WARNING_UNTESTED_NODE_VERSION := 1

.PHONY: corpus data help login whoami lint test synth bootstrap deploy seed smoke demo redteam eval ui destroy verify-teardown

help:
	@grep -E '^[a-z-]+:' Makefile | cut -d: -f1 | tr '\n' ' '; echo

login:    ## SSO login
	aws sso login --profile $(PROFILE)
whoami:
	aws sts get-caller-identity
lint:
	uv run ruff check . && uv run ruff format --check .
test: lint
	uv run pytest -q
synth:
	npx cdk synth --quiet
bootstrap:  ## one-time per account/region (run outside the app dir: no stacks yet breaks it)
	cd $$(mktemp -d) && npx cdk bootstrap aws://$$(aws sts get-caller-identity --query Account --output text)/$(AWS_REGION) --tags project=claimcouncil
deploy:
	npx cdk deploy --all --require-approval broadening
destroy:
	npx cdk destroy --all --force
verify-teardown:
	@echo "TODO: list resources tagged project=claimcouncil (Phase 1)"
data:  ## regenerate synthetic data (deterministic)
	uv run python -m data.generate
corpus:  ## regenerate the synthetic policy corpus
	uv run python -m data.corpus_gen
seed:  ## dry run; add APPLY=1 to write to DynamoDB
	uv run python -m scripts.seed $(if $(APPLY),--apply,)
demo:  ## live: 5 scenarios through the deployed orchestrator (costs cents; temp users; writes docs/results/demo.md)
	uv run python -m scripts.demo
redteam:  ## live: the adversarial set through the deployed orchestrator (cents; temp users; writes docs/results/redteam.md)
	uv run python -m scripts.redteam
smoke:  ## live auth matrix against the deployed gateway (creates and deletes temp users)
	uv run python -m scripts.gateway_smoke
eval ui:
	@echo "Not implemented yet"

PROFILE ?= claimcouncil
export AWS_PROFILE := $(PROFILE)
export AWS_REGION ?= us-east-1
export JSII_SILENCE_WARNING_UNTESTED_NODE_VERSION := 1

.PHONY: record-demo replay autonomy bakeoff corpus data help login whoami lint test synth bootstrap deploy seed smoke demo redteam eval ui ui-offline cli destroy verify-teardown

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
destroy:  ## turns Transaction Search off first (account-level, not a stack resource), then destroys every stack
	-uv run python -m scripts.transaction_search --off || echo 'WARNING: Transaction Search not reverted; run scripts.transaction_search --off by hand'
	npx cdk destroy --all --force
verify-teardown:  ## read-only: lists what `make destroy` left (exit 0 clean, 1 leftovers, 2 could not check)
	uv run python -m scripts.verify_teardown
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
bakeoff:  ## live: council vs cheaper model vs single agent (~$3-4; writes evals/BAKEOFF.md)
	uv run python -m evals.bakeoff --live $(ARGS)
eval:  ## score golden claims + red team + retrieval vs spec 4.9 (scripted, free); LIVE=1 uses real Bedrock models (~$1-2)
	uv run python -m evals.run $(if $(LIVE),--live,)
replay:  ## replay a stored decision: CLAIM=C-1001 [ARGS=--models] (read-only; --models costs cents)
	uv run python -m scripts.replay $(CLAIM) $(ARGS)
autonomy:  ## show or set autonomy levels and the kill switch: ARGS="--kill on" (live)
	uv run python -m scripts.autonomy $(ARGS)
ui:  ## Streamlit UI on localhost:8501 against the DEPLOYED stack (live: real models, cents per claim; asks before it starts)
	uv run python -m streamlit run ui/app.py --server.address localhost --server.port 8501
record-demo:  ## record docs/images/demo.{mp4,gif} (offline rehearsal; LIVE=1 records the deployed stack, cents)
	uv run --with playwright --with imageio-ffmpeg python -m scripts.record_demo $(if $(LIVE),--live,)
ui-offline:  ## same UI with scripted models on moto: free, no AWS
	CLAIMCOUNCIL_UI_OFFLINE=1 uv run python -m streamlit run ui/app.py --server.address localhost --server.port 8501
cli:  ## command line client; ARGS="--offline demo" (free) or ARGS="demo" (live, asks first)
	uv run python -m ui.cli $(ARGS)

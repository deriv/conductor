.PHONY: sync test test-cov eval eval-routing eval-review eval-validate web podman-build podman-run crawl-gorules crawl-buildship crawl-all slack-bot pre-flight

sync:
	uv sync

test:
	uv run python -m pytest ./tests

# Offline evals against the configured LiteLLM proxy (OPENAI_BASE_URL /
# OPENAI_API_KEY in .env). Each runner prints SKIP and exits 0 without one.
# See evals/README.md. Pass extra flags with EVAL_ARGS="--limit 10".
eval: eval-validate eval-routing eval-review

eval-validate:
	uv run python -m evals.routing.run --validate-only
	uv run python -m evals.review.run --validate-only

eval-routing:
	uv run python -m evals.routing.run $(EVAL_ARGS)

eval-review:
	uv run python -m evals.review.run $(EVAL_ARGS)

test-cov:
	uv run python -m pytest ./tests -x --tb=short -q --cov=. --cov-report=term-missing --cov-report=xml:coverage.xml --cov-report=html:coverage-html

web:
	BUILDAH_FORMAT=docker podman-compose up adk-web code-executor openclaw-browser --build

podman-build:
	podman build -t conductor .

podman-run:
	podman run --rm -it --env-file .env -p 127.0.0.1:8000:8000 conductor

crawl-gorules:
	uv run scripts/gorules/crawl_gorules_documentation.py
crawl-buildship:
	uv run scripts/buildship/crawl_buildship_documentation.py
crawl-all:
	uv run scripts/gorules/crawl_gorules_documentation.py
	uv run scripts/buildship/crawl_buildship_documentation.py

pre-flight:
	pre-commit run -a

SLACK_BOT_SERVICES := code-executor adk-server openclaw-browser slack-bot
SLACK_BOT_BUILD_SERVICES := code-executor openclaw-browser adk-server slack-bot

# Default image platform for adk-server and slack-bot. Override with PLATFORM=linux/arm64 if needed.
# Consumed by docker-compose.yml `platform:` on adk-server and slack-bot.
PLATFORM ?= linux/amd64
export PLATFORM

# `podman-compose up --build` schedules builds concurrently (asyncio.as_completed),
# which can race when multiple services share the same build context/args.
# Building each image sequentially up front and then starting with --no-build
# avoids the race and produces cleaner build output.
slack-bot:
	@set -e; \
	for svc in $(SLACK_BOT_BUILD_SERVICES); do \
		echo "==> Building $$svc [$(PLATFORM)]"; \
		BUILDAH_FORMAT=docker podman-compose build "$$svc" || exit 1; \
	done
	BUILDAH_FORMAT=docker podman-compose up --no-build $(SLACK_BOT_SERVICES)

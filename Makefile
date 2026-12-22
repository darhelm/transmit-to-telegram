# transmit-to-telegram — run `make help` for the list of commands.

-include .env

IMAGE_TEST := transmit-to-telegram:test
COMPOSE_FILES := -f docker-compose.yml
ifneq ($(filter 1 true yes,$(PUBLISH_PORT)),)
COMPOSE_FILES += -f docker-compose.ports.yml
endif
COMPOSE := docker compose $(COMPOSE_FILES)
# Same defaults as docker-compose.yml, for an .env without PUID/PGID.
RUN_UID := $(or $(PUID),10001)
RUN_GID := $(or $(PGID),10001)

.DEFAULT_GOAL := help
.PHONY: help env build up down restart logs ps test lint clean purge check-env data-dir plugins-fetch plugins-update

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  make %-15s %s\n", $$1, $$2}'

# The container runs as your user, but never as root: as root, 10001 is used instead.
env: ## Create .env from .env.example (never overwrites an existing one)
	@if [ -f .env ]; then echo ".env already exists; not touching it."; else \
		uid=$$(id -u); gid=$$(id -g); \
		if [ "$$uid" = 0 ]; then uid=10001; gid=10001; fi; \
		sed -e "s/^PUID=.*/PUID=$$uid/" -e "s/^PGID=.*/PGID=$$gid/" .env.example > .env && \
		chmod 600 .env && \
		echo "Created .env (container user $$uid:$$gid). Fill in BOT_TOKEN, ADMIN_ID, API_ID and API_HASH, then run: make up"; fi

check-env:
	@test -f .env || { echo "No .env yet. Run: make env"; exit 1; }
	@if [ "$(RUN_UID)" = 0 ] || [ "$(RUN_GID)" = 0 ]; then \
		echo "PUID/PGID in .env must not be 0: the bot must not run as root. Use e.g. 10001."; exit 1; fi

# ./data must belong to the container's user, or the bot can't write to it.
data-dir:
	@mkdir -p data
	@owner=$$(stat -c %u data 2>/dev/null || stat -f %u data); \
	if [ "$$owner" != "$(RUN_UID)" ]; then \
		if [ "$$(id -u)" = 0 ]; then chown -R $(RUN_UID):$(RUN_GID) data && \
			echo "Gave ./data to $(RUN_UID):$(RUN_GID)"; \
		else echo "./data is owned by user $$owner but the bot runs as $(RUN_UID)."; \
			echo "Fix it with: sudo chown -R $(RUN_UID):$(RUN_GID) data"; exit 1; fi; fi

build: check-env plugins-fetch ## Build the image
	$(COMPOSE) build

up: check-env data-dir plugins-fetch ## Build (if needed) and start the bot in the background
	$(COMPOSE) up -d --build

down: ## Stop and remove the container (data is kept)
	$(COMPOSE) down

restart: check-env data-dir ## Restart the bot
	$(COMPOSE) restart

logs: ## Follow the bot's logs
	$(COMPOSE) logs -f --tail=200

ps: ## Show container status
	$(COMPOSE) ps

test: ## Run lint and tests for the bot and the search service, in containers (no network)
	docker build --target test -t $(IMAGE_TEST) .
	docker run --rm --network none $(IMAGE_TEST)
	docker build --target test -t $(IMAGE_TEST)-search search
	docker run --rm --network none $(IMAGE_TEST)-search

lint: ## Run the linters only
	docker build --target test -t $(IMAGE_TEST) .
	docker run --rm --network none $(IMAGE_TEST) ruff check src tests
	docker build --target test -t $(IMAGE_TEST)-search search
	docker run --rm --network none $(IMAGE_TEST)-search ruff check src tests tools

# These have no license, so the repo can't include them. Runs in a container (no Python needed
# on the host); if it fails, search works without them.
plugins-fetch: ## Download the search plugins that aren't bundled (`make up` does this)
	@docker run --rm --user "$$(id -u):$$(id -g)" -v "$(CURDIR)/search:/search" \
		-e PYTHONDONTWRITEBYTECODE=1 python:3.12-slim python /search/tools/update_plugins.py --fetch \
		|| echo "Could not download the unbundled search plugins; continuing without them."

plugins-update: ## Check pinned search plugins for new versions; review diffs and accept each
	python3 search/tools/update_plugins.py

clean: ## Remove containers and images (keeps ./data)
	-$(COMPOSE) down --rmi local --remove-orphans
	-docker image rm -f $(IMAGE_TEST)
	-docker image rm -f $(IMAGE_TEST)-search

purge: ## Delete ./data: database, Telegram session and downloads (asks first)
	@printf "This deletes ./data (users, settings, session, downloads). Type 'yes' to continue: "; \
		read answer; [ "$$answer" = "yes" ] && rm -rf data && echo "Deleted ./data." || echo "Aborted."

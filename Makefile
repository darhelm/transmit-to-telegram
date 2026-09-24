# transmit-to-telegram — run `make help` for the list of commands.

-include .env

IMAGE_TEST := transmit-to-telegram:test
COMPOSE_FILES := -f docker-compose.yml
ifneq ($(filter 1 true yes,$(PUBLISH_PORT)),)
COMPOSE_FILES += -f docker-compose.ports.yml
endif
COMPOSE := docker compose $(COMPOSE_FILES)

.DEFAULT_GOAL := help
.PHONY: help env build up down restart logs ps test lint clean purge check-env

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  make %-9s %s\n", $$1, $$2}'

env: ## Create .env from .env.example (never overwrites an existing one)
	@if [ -f .env ]; then echo ".env already exists; not touching it."; else \
		sed -e "s/^PUID=.*/PUID=$$(id -u)/" -e "s/^PGID=.*/PGID=$$(id -g)/" .env.example > .env && \
		chmod 600 .env && \
		echo "Created .env. Fill in BOT_TOKEN, ADMIN_ID, API_ID and API_HASH, then run: make up"; fi

check-env:
	@test -f .env || { echo "No .env yet. Run: make env"; exit 1; }

build: check-env ## Build the image
	$(COMPOSE) build

up: check-env ## Build (if needed) and start the bot in the background
	@mkdir -p data
	$(COMPOSE) up -d --build

down: ## Stop and remove the container (data is kept)
	$(COMPOSE) down

restart: check-env ## Restart the bot
	$(COMPOSE) restart

logs: ## Follow the bot's logs
	$(COMPOSE) logs -f --tail=200

ps: ## Show container status
	$(COMPOSE) ps

test: ## Run lint and the test suite in a container (no network)
	docker build --target test -t $(IMAGE_TEST) .
	docker run --rm --network none $(IMAGE_TEST)

lint: ## Run the linter only
	docker build --target test -t $(IMAGE_TEST) .
	docker run --rm --network none $(IMAGE_TEST) ruff check src tests

clean: ## Remove containers and images (keeps ./data)
	-$(COMPOSE) down --rmi local --remove-orphans
	-docker image rm -f $(IMAGE_TEST)

purge: ## Delete ./data: database, Telegram session and downloads (asks first)
	@printf "This deletes ./data (users, settings, session, downloads). Type 'yes' to continue: "; \
		read answer; [ "$$answer" = "yes" ] && rm -rf data && echo "Deleted ./data." || echo "Aborted."

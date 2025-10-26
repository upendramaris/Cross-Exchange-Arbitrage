.PHONY: install format lint test run migrate up down logs clean help db-shell redis-cli build restart

# Colors for output
GREEN  := \033[0;32m
YELLOW := \033[0;33m
NC     := \033[0m # No Color

##@ Development

install: ## Install Python dependencies
	@echo "$(GREEN)Installing Python dependencies...$(NC)"
	python3.11 -m pip install --upgrade pip
	python3.11 -m pip install -r requirements.txt

format: ## Format code with black and ruff
	@echo "$(GREEN)Formatting code...$(NC)"
	black arbitrage/ tests/
	ruff check arbitrage/ tests/ --fix

lint: ## Lint code with ruff and mypy
	@echo "$(GREEN)Linting code...$(NC)"
	ruff check arbitrage/ tests/
	mypy arbitrage/

test: ## Run tests with coverage
	@echo "$(GREEN)Running tests...$(NC)"
	pytest tests/ -v --cov=arbitrage --cov-report=html --cov-report=term

test-quick: ## Run tests without coverage (faster)
	@echo "$(GREEN)Running tests (quick mode)...$(NC)"
	pytest tests/ -v

test-file: ## Run specific test file (usage: make test-file FILE=tests/test_rebalancer.py)
	@echo "$(GREEN)Running $(FILE)...$(NC)"
	pytest $(FILE) -v

##@ Application

run: ## Run application locally (without Docker)
	@echo "$(GREEN)Starting application...$(NC)"
	python -m arbitrage.main

run-mvp: ## Run MVP detector script
	@echo "$(GREEN)Running MVP arbitrage detector...$(NC)"
	python mvp_arbitrage_detector.py

run-sim: ## Run synthetic feed generator
	@echo "$(GREEN)Running synthetic feed generator...$(NC)"
	python scripts/sim_feed.py basic

##@ Docker

up: ## Start all Docker services
	@echo "$(GREEN)Starting Docker services...$(NC)"
	docker-compose up -d
	@echo "$(YELLOW)Waiting for services to be healthy...$(NC)"
	@sleep 5
	@docker-compose ps

down: ## Stop all Docker services
	@echo "$(GREEN)Stopping Docker services...$(NC)"
	docker-compose down

build: ## Build Docker images
	@echo "$(GREEN)Building Docker images...$(NC)"
	docker-compose build

restart: ## Restart all Docker services
	@echo "$(GREEN)Restarting Docker services...$(NC)"
	docker-compose restart

logs: ## Tail application logs
	@echo "$(GREEN)Tailing application logs (Ctrl+C to stop)...$(NC)"
	docker-compose logs -f app

logs-all: ## Tail all service logs
	@echo "$(GREEN)Tailing all logs (Ctrl+C to stop)...$(NC)"
	docker-compose logs -f

ps: ## Show running containers
	@docker-compose ps

##@ Database

migrate: ## Run database migrations
	@echo "$(GREEN)Running database migrations...$(NC)"
	alembic upgrade head

migrate-create: ## Create new migration (usage: make migrate-create MSG="description")
	@echo "$(GREEN)Creating new migration...$(NC)"
	alembic revision --autogenerate -m "$(MSG)"

migrate-down: ## Rollback last migration
	@echo "$(GREEN)Rolling back last migration...$(NC)"
	alembic downgrade -1

db-shell: ## Connect to PostgreSQL database
	@echo "$(GREEN)Connecting to database...$(NC)"
	docker-compose exec db psql -U arbitrage -d arb

db-reset: ## Reset database (WARNING: destroys all data)
	@echo "$(YELLOW)WARNING: This will destroy all data!$(NC)"
	@read -p "Are you sure? [y/N] " -n 1 -r; \
	echo; \
	if [[ $$REPLY =~ ^[Yy]$$ ]]; then \
		docker-compose down -v; \
		docker-compose up -d db redis; \
		sleep 5; \
		make migrate; \
	fi

redis-cli: ## Connect to Redis CLI
	@echo "$(GREEN)Connecting to Redis...$(NC)"
	docker-compose exec redis redis-cli

##@ Cleanup

clean: ## Remove Python cache files
	@echo "$(GREEN)Cleaning cache files...$(NC)"
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete
	find . -type f -name "*.pyo" -delete
	find . -type f -name "*.py,cover" -delete
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage

clean-all: clean ## Remove all generated files and Docker volumes
	@echo "$(YELLOW)Removing Docker volumes...$(NC)"
	docker-compose down -v
	rm -rf postgres_data redis_data

##@ Monitoring

health: ## Check application health
	@echo "$(GREEN)Checking application health...$(NC)"
	@curl -s http://localhost:8080/health | jq '.' || echo "$(YELLOW)API not available$(NC)"

metrics: ## View Prometheus metrics
	@echo "$(GREEN)Fetching metrics...$(NC)"
	@curl -s http://localhost:9090/metrics | head -n 50

balances: ## Check account balances
	@echo "$(GREEN)Fetching balances...$(NC)"
	@curl -s http://localhost:8080/balances | jq '.' || echo "$(YELLOW)API not available$(NC)"

inventory: ## Check inventory rebalancing status
	@echo "$(GREEN)Fetching inventory status...$(NC)"
	@curl -s http://localhost:8080/inventory | jq '.' || echo "$(YELLOW)API not available$(NC)"

kill-switch-on: ## Enable kill switch (stop trading)
	@echo "$(YELLOW)Enabling kill switch...$(NC)"
	@curl -s -X POST http://localhost:8080/controls/kill_switch \
		-H "Content-Type: application/json" \
		-d '{"enabled": true}' | jq '.'

kill-switch-off: ## Disable kill switch (resume trading)
	@echo "$(GREEN)Disabling kill switch...$(NC)"
	@curl -s -X POST http://localhost:8080/controls/kill_switch \
		-H "Content-Type: application/json" \
		-d '{"enabled": false}' | jq '.'

##@ Help

help: ## Display this help message
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make \033[36m<target>\033[0m\n"} /^[a-zA-Z_-]+:.*?##/ { printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2 } /^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) } ' $(MAKEFILE_LIST)

.DEFAULT_GOAL := help

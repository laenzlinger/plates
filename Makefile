.DEFAULT_GOAL := help

OUT := ./out

install: ## Install dependencies into venv
	mise exec -- uv sync --locked

generate: ## Generate G-code and SVG preview for all examples
	@mkdir -p $(OUT)
	mise exec -- uv run --locked python3 plates.py examples/label.yaml --output-dir $(OUT)
	mise exec -- uv run --locked python3 plates.py examples/panel.yaml --output-dir $(OUT)
	mise exec -- uv run --locked python3 plates.py examples/framed-label.yaml --output-dir $(OUT)

preview: ## Generate SVG previews only (fast, no toolpath computation)
	@mkdir -p $(OUT)
	mise exec -- uv run --locked python3 plates.py examples/label.yaml --output-dir $(OUT) --preview-only
	mise exec -- uv run --locked python3 plates.py examples/panel.yaml --output-dir $(OUT) --preview-only
	mise exec -- uv run --locked python3 plates.py examples/framed-label.yaml --output-dir $(OUT) --preview-only

gcode: ## Generate G-code only for all examples
	@mkdir -p $(OUT)
	mise exec -- uv run --locked python3 plates.py examples/label.yaml --output-dir $(OUT) --gcode-only
	mise exec -- uv run --locked python3 plates.py examples/panel.yaml --output-dir $(OUT) --gcode-only
	mise exec -- uv run --locked python3 plates.py examples/framed-label.yaml --output-dir $(OUT) --gcode-only

lint: ## Run ruff linter
	mise exec -- ruff check .

test: ## Run unit tests
	mise exec -- uv run --locked python3 -m pytest

cov: ## Run tests with coverage report
	mise exec -- uv run --locked python3 -m pytest --cov=. --cov-report=term-missing --ignore=tests

fmt: ## Format code with ruff
	mise exec -- ruff format .

clean: ## Remove generated output
	rm -rf $(OUT)

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

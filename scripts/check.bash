#!/usr/bin/env bash
#desc           :Runs every gate: lock check, format, lint, type check, import contracts, and the unit tests with coverage.
#===============================================================================

set -euo pipefail

main() {
  local root
  root=$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
  cd -- "$root"
  uv lock --check
  uv run --frozen ruff format --check .
  uv run --frozen ruff check .
  uv run --frozen basedpyright
  uv run --frozen lint-imports
  uv run --frozen pytest --cov --cov-report=term-missing
}

main "$@"

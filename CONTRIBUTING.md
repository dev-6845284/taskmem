# Contributing

Thanks for helping. Issues and pull requests are welcome.

- **Open an issue first** for anything larger than a small fix, so we can agree on the shape.
- **Synthetic data only.** Tests, fixtures, examples, logs and screenshots must not contain real
  vault content (task, fact or project titles, session ids, host names, personal paths). Use the
  helpers in `tests/` (`taskworld.py`, `conftest.py`) to build a throwaway vault.
- **Dev install:** `pip install -e '.[dev]'` (or `uv sync --extra dev` for the locked versions).
- **Checks before a pull request:** `python -P -m pytest -q` and `ruff check .` pass. Code rules:
  module ≤ 400 lines, function ≤ 50 lines, cyclomatic complexity ≤ 12.
- **Contract changes** (note front matter, MCP tool names or arguments, `tm export graph` output)
  need a schema update under `taskmem/schema/` and a note in the pull request; TRAM Kit reads the
  graph export.
- Keep commits small, with a message that says what changes and why.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).

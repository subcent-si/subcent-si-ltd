# subcent-si-ltd

Subcent SI Ltd. internal services package.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

python -m unittest discover -s tests -v
ruff check .
ruff format --check .
mypy
```

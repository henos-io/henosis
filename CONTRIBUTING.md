# Contributing to henosis

Thanks for your interest. henosis is an early preview, so the most useful contributions
right now are:

- **Trying it on your own systems** and telling us where it breaks or doesn't fit.
- **Connector requests**: which historian, CMMS, GIS or document store you need.
- **Bug reports** with the steps to reproduce them.
- **Small fixes** to code, docs and examples.

For anything bigger, such as a new connector or a change to the ontology grammar, open an
issue first so we can agree the approach before you write the code.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.11+.

```bash
git clone https://github.com/henos-io/henosis.git
cd henosis
uv sync
uv run henosis canvas --example halcyon-basin   # check it runs
```

## Before you open a pull request

CI runs the same checks:

```bash
uv run ruff check .
uv run mypy
uv run pytest -q
```

- Add tests for behaviour you change. The integration tests under `tests/integration`
  run against the bundled examples, so prefer those for anything a user would see.
- Keep commits focused, with a short message such as `fix(select): ...` or
  `docs: ...`.
- Keep code comments to a line or two. Put design reasoning in the pull request.

## Questions and security

Open an issue for questions, or email [chris.bouras@henos.io](mailto:chris.bouras@henos.io).
Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a
public issue.

By contributing, you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE).

Read [ARCHITECTURE.md](ARCHITECTURE.md) first.

## Working here

Use Python 3.11 or newer with pytest installed. Run the suite before sending a change:

```bash
python3 -m pytest -q
```

Document only commands that exist: `tests/test_docs_commands.py` probes every fenced `lexicon` line in `docs/**/*.md` and the adapters against `<subcommand> --help`.

Never touch a real vault. Rehearse flows in a temp directory with a local bare remote, and keep credentials and personal content out of this repo.

See [Setup](docs/SETUP.md) for local configuration and [Publishing](docs/PUBLISHING.md) for build and release steps.

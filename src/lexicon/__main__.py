"""Make ``python3 -m lexicon`` equivalent to the ``lexicon`` script."""

from lexicon.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

"""Command printed by deployed controllers for streaming samples from stdin."""

from .iq.tx.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

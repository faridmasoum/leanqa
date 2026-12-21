"""`python -m leanqa`: the leanqa command, for an install whose scripts folder is not on PATH (a project's venv)."""

from .cli import app

if __name__ == "__main__":
    app()

"""Load user and checkout settings without overriding the process environment."""

from pathlib import Path

from dotenv import load_dotenv

from handiwork_core import paths


def load_settings():
    load_dotenv(paths.core_env_file(), override=False)
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)

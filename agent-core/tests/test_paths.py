import os
import stat

import pytest

from handiwork_core import paths


@pytest.fixture
def env(tmp_path):
    return {
        "HANDIWORK_CONFIG_DIR": str(tmp_path / "config" / "handiwork"),
        "HANDIWORK_DATA_DIR": str(tmp_path / "data"),
        "HANDIWORK_LOGS_DIR": str(tmp_path / "logs"),
    }


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_locations_follow_the_overrides(env, tmp_path):
    assert paths.token_file(env) == tmp_path / "config" / "handiwork" / "token"
    assert paths.core_env_file(env) == tmp_path / "config" / "handiwork" / "core.env"
    assert paths.default_db(env) == tmp_path / "data" / "handiwork.db"
    assert paths.logs_dir(env) == tmp_path / "logs"


def test_defaults_are_the_documented_places():
    home = os.path.expanduser("~")
    assert str(paths.config_dir({})) == f"{home}/.config/handiwork"
    assert str(paths.data_dir({})) == f"{home}/Library/Application Support/Handiwork"
    assert str(paths.logs_dir({})) == f"{home}/Library/Logs/Handiwork"


def test_a_missing_token_is_created_private_and_then_reused(env):
    token = paths.ensure_token(env)
    assert len(token) == 43
    assert mode(paths.token_file(env)) == 0o600
    assert mode(paths.config_dir(env)) == 0o700
    assert paths.ensure_token(env) == token
    assert paths.read_token(env) == token


def test_an_existing_token_is_never_replaced(env):
    paths.write_private(paths.token_file(env), "kept-token\n")
    assert paths.ensure_token(env) == "kept-token"
    assert paths.token_file(env).read_text() == "kept-token\n"


def test_a_token_in_the_environment_wins_and_is_never_written(env):
    env = env | {"HANDIWORK_API_TOKEN": "from-env"}
    assert paths.ensure_token(env) == "from-env"
    assert not paths.token_file(env).exists()


def test_an_empty_token_file_does_not_count(env):
    paths.write_private(paths.token_file(env), "\n")
    assert paths.read_token(env) is None


def test_write_private_replaces_atomically_and_tightens_the_folder(env, tmp_path):
    folder = tmp_path / "config" / "handiwork"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    target = paths.write_private(folder / "core.env", "A=1\n")
    paths.write_private(target, "A=2\n")
    assert target.read_text() == "A=2\n"
    assert mode(target) == 0o600
    assert mode(folder) == 0o700
    assert [p.name for p in folder.iterdir()] == ["core.env"]

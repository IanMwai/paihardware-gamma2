"""PAI_CONFIG / PAI_DASHBOARD_PORT: per-machine defaults (theta) without editing configs/default.yaml."""
from pathlib import Path

from gpu_power_monitor import cli


def test_default_config_is_default_yaml(monkeypatch):
    monkeypatch.setenv("PAI_CONFIG", "")
    assert cli._default_config() == cli._repo_root() / "configs" / "default.yaml"


def test_pai_config_names_a_repo_config(monkeypatch):
    monkeypatch.setenv("PAI_CONFIG", "theta.yaml")
    path = cli._default_config()
    assert path == cli._repo_root() / "configs" / "theta.yaml"
    # the VM is told which config to load by name
    assert cli._vm_config_name(path) == "theta.yaml"


def test_pai_config_accepts_configs_prefix_and_absolute(monkeypatch, tmp_path):
    monkeypatch.setenv("PAI_CONFIG", "configs/theta.yaml")
    assert cli._default_config() == cli._repo_root() / "configs" / "theta.yaml"
    other = tmp_path / "x.yaml"
    monkeypatch.setenv("PAI_CONFIG", str(other))
    assert cli._default_config() == other


def test_default_yaml_is_not_passed_to_the_vm():
    assert cli._vm_config_name(cli._repo_root() / "configs" / "default.yaml") is None


def test_dashboard_port_default_and_override(monkeypatch):
    monkeypatch.setenv("PAI_DASHBOARD_PORT", "")
    assert cli._default_port() == 8000
    monkeypatch.setenv("PAI_DASHBOARD_PORT", "8050")
    assert cli._default_port() == 8050


def test_port_flag_defaults_to_none_so_env_applies():
    parser = cli.build_parser()
    assert parser.parse_args(["hardware"]).port is None
    assert parser.parse_args(["hardware", "--port", "9001"]).port == 9001


def test_unreadable_dotenv_is_skipped(monkeypatch, tmp_path):
    from gpu_power_monitor import config

    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / ".env").write_text("PAI_X_TEST=1\n")
    locked.chmod(0)
    try:
        monkeypatch.chdir(tmp_path)
        config.load_dotenv(locked / ".env")  # must not raise
    finally:
        locked.chmod(0o755)

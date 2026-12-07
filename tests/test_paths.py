from pathlib import Path

from hark_paths import default_api_keys_path, resolve_user_paths


def test_hark_home_override_precedes_legacy(tmp_path):
    legacy = tmp_path / ".hark"
    legacy.mkdir()
    (legacy / "config.json").write_text("{}", encoding="utf-8")
    override = tmp_path / "chosen"
    paths = resolve_user_paths({"HARK_HOME": str(override)}, tmp_path, "linux")
    assert paths.root == override
    assert paths.source == "environment:HARK_HOME"


def test_existing_legacy_profile_is_kept_in_place(tmp_path):
    legacy = tmp_path / ".hark"
    legacy.mkdir()
    (legacy / "config.json").write_text("{}", encoding="utf-8")
    paths = resolve_user_paths({}, tmp_path, "linux")
    assert paths.root == legacy
    assert paths.legacy is True


def test_empty_or_unrelated_legacy_directory_does_not_override_platform_default(tmp_path):
    legacy = tmp_path / ".hark"
    legacy.mkdir()
    (legacy / "notes.txt").write_text("not a HARK profile", encoding="utf-8")
    paths = resolve_user_paths({}, tmp_path, "linux")
    assert paths.root == tmp_path / ".local" / "share" / "hark"
    assert paths.legacy is False


def test_windows_prefers_local_appdata(tmp_path):
    base = tmp_path / "LocalAppData"
    paths = resolve_user_paths({"LOCALAPPDATA": str(base)}, tmp_path, "win32")
    assert paths.root == base / "Hark"


def test_windows_uses_roaming_appdata_as_fallback(tmp_path):
    base = tmp_path / "Roaming"
    paths = resolve_user_paths({"APPDATA": str(base)}, tmp_path, "win32")
    assert paths.root == base / "Hark"


def test_windows_has_home_fallback(tmp_path):
    paths = resolve_user_paths({}, tmp_path, "win32")
    assert paths.root == tmp_path / "AppData" / "Local" / "Hark"


def test_macos_uses_application_support(tmp_path):
    paths = resolve_user_paths({}, tmp_path, "darwin")
    assert paths.root == tmp_path / "Library" / "Application Support" / "Hark"


def test_linux_uses_absolute_xdg_data_home(tmp_path):
    base = tmp_path / "xdg-data"
    paths = resolve_user_paths({"XDG_DATA_HOME": str(base)}, tmp_path, "linux")
    assert paths.root == base / "hark"


def test_linux_ignores_relative_xdg_data_home(tmp_path):
    paths = resolve_user_paths({"XDG_DATA_HOME": "relative"}, tmp_path, "linux")
    assert paths.root == tmp_path / ".local" / "share" / "hark"


def test_path_contracts_are_derived_from_one_root(tmp_path):
    paths = resolve_user_paths({"HARK_HOME": str(tmp_path / "profile")}, tmp_path, "linux")
    assert paths.config_file == paths.root / "config.json"
    assert paths.mcp_config_file == paths.root / "mcp.json"
    assert paths.api_keys_file == paths.root / "keys.json"
    assert paths.continuity_file == paths.root / "sessions.jsonl"


def test_keys_path_override(tmp_path):
    custom = tmp_path / "custom-keys.json"
    assert default_api_keys_path({"HARK_KEYS_PATH": str(custom)}, tmp_path, "linux") == custom


def test_legacy_keys_file_is_read_when_new_path_is_absent(tmp_path):
    legacy = tmp_path / ".config" / "gemini-api" / "keys.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"keys": []}', encoding="utf-8")
    assert default_api_keys_path({}, tmp_path, "linux") == legacy


def test_new_keys_file_takes_precedence_over_legacy(tmp_path):
    legacy = tmp_path / ".config" / "gemini-api" / "keys.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"keys": []}', encoding="utf-8")
    current = tmp_path / ".local" / "share" / "hark" / "keys.json"
    current.parent.mkdir(parents=True)
    current.write_text('{"keys": []}', encoding="utf-8")
    assert default_api_keys_path({}, tmp_path, "linux") == current

 
def test_auxiliary_runtime_stores_share_the_resolved_user_root(tmp_path, monkeypatch):
    root = tmp_path / "hark-user-data"
    monkeypatch.setenv("HARK_HOME", str(root))

    from hark.agent.dictate import _default_base_dir as _dictate_base_dir
    from hark.agent.evolve import _default_base_dir
    from hark.agent.runner import _default_snapshot_root
    from hark.llm.embeddings import _default_vector_db_path
    from hark_tools import _default_timer_path

    assert _default_base_dir() == root
    assert _dictate_base_dir() == root
    assert _default_snapshot_root() == root / "snapshots"
    assert _default_vector_db_path() == root / "vectors.sqlite"
    assert _default_timer_path() == root / "timers.json"


def test_timer_only_legacy_profile_is_preserved(tmp_path):
    legacy = tmp_path / ".hark"
    legacy.mkdir()
    (legacy / "timers.json").write_text("[]", encoding="utf-8")

    paths = resolve_user_paths({}, tmp_path, "linux")

    assert paths.root == legacy
    assert paths.legacy is True

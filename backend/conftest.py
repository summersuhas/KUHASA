import pytest

import app as app_module
import explain
from storage import LocalSns, LocalTable


@pytest.fixture(autouse=True)
def isolated_app(tmp_path, monkeypatch):
    """Give every test a fresh JSON table and SNS stub (no shared local_state.json)."""
    monkeypatch.setenv("LOCAL_STATE_PATH", str(tmp_path / "default_local_state.json"))
    table = LocalTable(str(tmp_path / "local_state.json"))
    sns = LocalSns()
    monkeypatch.setattr(app_module, "_TABLE", table)
    monkeypatch.setattr(app_module, "_SNS", sns)
    monkeypatch.setattr(app_module, "_IS_LOCAL", True)
    monkeypatch.setenv("DISABLE_BEDROCK", "1")
    monkeypatch.setenv("DISABLE_POLLY", "1")
    explain.clear_cache()
    yield table, sns
    explain.clear_cache()

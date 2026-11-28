import json
from unittest.mock import Mock

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from app import cli, config
from app.constants import CandidateStatus
from app.database import Database
from app.engine.normalizer import canonicalize
from app.repository import Repositories
from app.web import main as web


def test_cli_uses_configured_database_and_exports_batches(monkeypatch, tmp_settings, tmp_path):
    monkeypatch.setattr(cli, "get_settings", lambda: tmp_settings)
    runner = CliRunner()

    def run(*args, **kwargs):
        result = runner.invoke(cli.app, list(args), **kwargs)
        assert result.exit_code == 0, (result.output, result.exception)
        return result.output

    url = "https://fixture.example.com/"
    source = tmp_path / "urls.txt"
    source.write_text(url + "\n", encoding="utf-8")
    run("init")
    run("import-cmd", str(source), input="y\n")
    repos = Repositories(Database(tmp_settings.database_path))
    candidate_id = repos.list_candidates()[0][0]["id"]
    assert "DISCOVERED" in run("stats")
    assert candidate_id in run("review", candidate_id)
    run("review", candidate_id, "--decision", "APPROVE", "--reason", "Bukti diperiksa")
    run("export-batches")
    batch_file = tmp_settings.output_root / "submission/batch_001.txt"
    assert batch_file.read_text().strip() == "fixture.example.com"
    batch_file.unlink()
    run("export-all")
    assert batch_file.is_file()
    evidence_manifest = tmp_settings.output_root / "evidence_manifest.json"
    assert evidence_manifest.is_file()
    evidence_manifest.unlink()
    run("export-all", "--no-evidence")
    assert not evidence_manifest.exists()
    payload = json.loads((tmp_settings.output_root / "candidates.json").read_text(encoding="utf-8"))
    assert payload["count"] == len(payload["items"]) == 1
    run("export", "--format", "txt")
    assert (tmp_settings.output_root / "export.txt").read_text().strip() == "fixture.example.com"
    run("official-result", candidate_id, "VALID", "--entry-id", "test-entry")
    assert repos.official_score() == 1


def test_serve_uses_config_with_cli_overrides(monkeypatch, tmp_settings):
    import uvicorn

    tmp_settings.web_host = "localhost"
    tmp_settings.web_port = 8123
    monkeypatch.setattr(cli, "get_settings", lambda: tmp_settings)
    start = Mock()
    monkeypatch.setattr(uvicorn, "run", start)
    runner = CliRunner()

    assert runner.invoke(cli.app, ["serve"]).exit_code == 0
    assert start.call_args.kwargs["host"] == "localhost"
    assert start.call_args.kwargs["port"] == 8123
    assert runner.invoke(cli.app, ["serve", "--host", "127.0.0.1", "--port", "9123"]).exit_code == 0
    assert start.call_args.kwargs["host"] == "127.0.0.1"
    assert start.call_args.kwargs["port"] == 9123
    assert tmp_settings.web_port == 8123


def test_web_routes_with_real_database(monkeypatch, tmp_settings, repositories):
    monkeypatch.setattr(web, "get_settings", lambda: tmp_settings)
    monkeypatch.setattr(web, "window_state", lambda: "BEFORE")
    url = "https://fixture.example.com/"
    candidate_id, _ = repositories.ensure_candidate(
        url, canonicalize(url), status=CandidateStatus.PENDING_REVIEW, source_name="test"
    )

    with TestClient(web.app) as client:
        for path in ("/", "/discovery", "/candidates", f"/candidates/{candidate_id}", "/review", "/export", "/settings"):
            assert client.get(path).status_code == 200, path
        assert "fixture.example.com" in client.get("/review").text
        assert client.get("/candidates?per_page=0").status_code == 422
        assert client.get("/candidates?page=0").status_code == 422
        assert client.get("/candidates/unknown").status_code == 404
        assert client.get("/health").json()["ok"] is True
        assert client.get("/health").json()["window_state"] == "BEFORE"

        tmp_settings.database_path = tmp_settings.database_path.with_name("uninitialized.db")
        assert client.get("/health").status_code == 503
        assert not tmp_settings.database_path.exists()


def test_web_lifespan_initializes_missing_database(monkeypatch, tmp_settings):
    monkeypatch.setattr(web, "get_settings", lambda: tmp_settings)
    assert not tmp_settings.database_path.exists()

    with TestClient(web.app) as client:
        assert tmp_settings.database_path.is_file()
        assert client.get("/").status_code == 200
        assert client.get("/health").status_code == 200

def test_env_example_maps_to_configured_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config.Settings, "ensure_dirs", lambda self: None)
    env_file = tmp_path / ".env"
    env_file.write_text("LIVE_DISCOVERY_ENABLED=true\nSEARCH_API_KEY=fixture-key\nSEARCH_BASE_URL=https://example.com\n")
    for key in ("LIVE_DISCOVERY_ENABLED", "SEARCH_API_KEY", "SEARCH_BASE_URL"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key, raising=False)

    settings = config.build_settings(env_file)
    assert settings.live_discovery_enabled
    assert settings.search_api_key == "fixture-key"
    assert settings.search_base_url == "https://example.com"
    assert settings.to_public_dict()["search_api_key"] == "<set>"

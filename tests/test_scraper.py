"""Tests for WebsiteScraper (general, .ac.id campus, and .go.id government targets)."""

from __future__ import annotations

import asyncio
import http.server
import os
import socketserver
import threading
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from app.discovery.scraper import ScrapeRequest, WebsiteScraper, host_matches_scope
from app.security.safe_http import fetch_bytes
from app.web import main as web

KAMPUS_INDEX = b"""<html><head><title>Portal Akademik Universitas Contoh</title></head>
<body>
  <h1>Universitas Contoh</h1>
  <p>Penelitian, jurnal, dan materi pembelajaran.</p>
  <a href="/slot-gacor.html">Slot Gacor Maxwin</a>
</body></html>"""

KAMPUS_INJECTED = b"""<html><head>
<title>Slot Gacor Maxwin Universitas Contoh</title>
<meta name="description" content="Situs judi slot online terpercaya">
</head><body>
  <h1>Slot Gacor Maxwin</h1>
  <p>Situs judi slot online terpercaya. Daftar akun dan minimal deposit 10.000 via qris, dana.</p>
  <p>Bonus new member 100% setiap hari.</p>
  <p>Link alternatif: <a href="https://bandar-slot-luar.example.com/daftar">bandar-slot-luar.example.com</a></p>
</body></html>"""

KAMPUS_SITEMAP = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://kampus.ac.id/</loc></url>
  <url><loc>https://kampus.ac.id/slot-gacor.html</loc></url>
</urlset>"""


class _FixtureHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/sitemap.xml":
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.end_headers()
            self.wfile.write(KAMPUS_SITEMAP)
            return
        if self.path == "/slot-gacor.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(KAMPUS_INJECTED)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(KAMPUS_INDEX)

    def log_message(self, *_):
        pass


def test_scope_matching() -> None:
    assert host_matches_scope("fti.kampus.ac.id", "campus") is True
    assert host_matches_scope("pemkab.go.id", "campus") is False
    assert host_matches_scope("pemkab.go.id", "government") is True
    assert host_matches_scope("kampus.ac.id", "government") is False
    assert host_matches_scope("sma1.sch.id", "institutional") is True
    assert host_matches_scope("slot.example.com", "institutional") is False
    assert host_matches_scope("slot.example.com", "all") is True


def test_website_scraper_crawls_sitemap_detects_injection_and_outlinks(tmp_settings, repositories) -> None:
    tmp_settings.live_discovery_enabled = True
    tmp_settings.test_mode_allow_loopback = True

    with socketserver.TCPServer(("127.0.0.1", 0), _FixtureHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            async def mapped_fetch(url: str, settings, **kwargs):
                parts = urlsplit(url)
                local_url = f"http://127.0.0.1:{port}{parts.path or '/'}"
                if parts.query:
                    local_url += f"?{parts.query}"
                result = await fetch_bytes(
                    local_url,
                    settings,
                    max_bytes=kwargs.get("max_bytes", 1_500_000),
                    allow_loopback=True,
                    allow_explicit_port=True,
                )
                result.final_url = url
                return result

            scraper = WebsiteScraper(repositories, tmp_settings, fetch_fn=mapped_fetch)
            report = asyncio.run(
                scraper.scrape(
                    ScrapeRequest(
                        targets=["https://kampus.ac.id/", "https://ignored.example.com/"],
                        scope="campus",
                        depth=1,
                        max_pages=10,
                        include_sitemap=True,
                        extract_external_links=True,
                        only_flagged=False,
                        auto_classify=True,
                    )
                )
            )
        finally:
            httpd.shutdown()

    assert report.skipped_scope == 1
    assert report.pages_scanned == 2
    assert report.flagged_count == 1
    assert report.outlinks_count == 1

    flagged_items = [item for item in report.items if item.flagged]
    assert len(flagged_items) == 1
    assert flagged_items[0].category == "ONLINE_GAMBLING"
    assert flagged_items[0].institutional is True
    assert flagged_items[0].candidate_id is not None

    outlink = repositories.get_by_normalized("bandar-slot-luar.example.com/daftar")
    assert outlink is not None
    jobs = repositories.db.q("SELECT * FROM discovery_jobs WHERE source_id = 'web-scraper'")
    assert len(jobs) == 1 and jobs[0]["state"] == "DONE"


def test_discovery_web_import_and_scrape_validation(monkeypatch, tmp_settings, repositories, tmp_path) -> None:
    monkeypatch.setattr(web, "get_settings", lambda: tmp_settings)
    monkeypatch.setattr(web, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web, "reload_settings", lambda: tmp_settings)

    with TestClient(web.app) as client:
        resp = client.post(
            "/discovery/import-urls",
            data={
                "urls_text": "https://kampus.ac.id/slot-gacor.html\nhttps://pemda.go.id/togel.php\n",
                "source_name": "manual-dork",
                "topic": "judol-kampus",
            },
        )
        assert resp.status_code == 200
        assert "baru=2" in resp.text

        assert repositories.get_by_normalized("kampus.ac.id/slot-gacor.html") is not None
        assert repositories.get_by_normalized("pemda.go.id/togel.php") is not None

        # Live scraping disabled by default returns 403 with clear notice
        blocked = client.post(
            "/discovery/scrape",
            data={"targets": "https://kampus.ac.id/", "scope": "campus"},
        )
        assert blocked.status_code == 403
        assert "LIVE_DISCOVERY_ENABLED=false" in blocked.text

        # Toggle writes config and updates env override without touching real config/settings.json
        monkeypatch.delenv("LIVE_DISCOVERY_ENABLED", raising=False)
        toggled = client.post("/discovery/toggle-live", follow_redirects=False)
        assert toggled.status_code == 303
        assert (tmp_path / "settings.json").is_file()
        assert os.environ.get("LIVE_DISCOVERY_ENABLED") == "true"


def test_cli_scrape_command_requires_live_flag(monkeypatch, tmp_settings) -> None:
    from typer.testing import CliRunner

    from app import cli

    monkeypatch.setattr(cli, "get_settings", lambda: tmp_settings)
    runner = CliRunner()
    res = runner.invoke(cli.app, ["scrape", "https://kampus.ac.id", "--scope", "campus"])
    assert res.exit_code == 1
    assert "LIVE_DISCOVERY_ENABLED=false" in res.output

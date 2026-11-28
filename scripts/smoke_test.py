"""Smoke test: E2E against a controlled local fixture server (stdlib http.server).

Runs a small HTTP server on 127.0.0.1:port serving a gambling-ish page, then
exercises import -> verify -> classify -> review -> export batch.
Test-mode loopback is allowed; production refuses it.

The imported URL uses an example domain. The verifier's fixture resolver only
accepts the local server URL, so the smoke test needs no outbound network access.
"""

from __future__ import annotations

import asyncio
import http.server
import socketserver
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.database import Database
from app.engine.evidence import EvidenceStore
from app.engine.pipeline import Pipeline
from app.engine.verifier import VerificationEngine
from app.models import ReviewRequest
from app.repository import Repositories
from app.security.safe_http import fetch_bytes
from app.security.ssrf import resolve_public

PAGE = b"""<html><head><title>Bandar Slot Gacor</title>
<meta name="description" content="Situs slot online terpercaya">
</head><body>
<h1>Slot Gacor Maxwin</h1>
<p>Daftar sekarang dan dapatkan bonus new member 100%.</p>
<p>Minimal deposit 10.000 via dana, qris, gopay.</p>
<p>Link alternatif: <a href="http://slot.example.com/">slot.example.com</a></p>
<script>alert('untrusted JS')</script>
</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *_):
        pass  # quiet


def main():
    with TemporaryDirectory(prefix="judolwatch-smoke-") as directory, socketserver.TCPServer(
        ("127.0.0.1", 0), Handler
    ) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        root = Path(directory)
        print(f"fixture on {base}")

        settings = Settings(
            app_env="test",
            test_mode_allow_loopback=True,
            live_verification_enabled=True,
            live_discovery_enabled=True,
            database_path=root / "smoke.db",
            storage_root=root / "storage",
            output_root=root / "output",
            ai_enabled=False,
            browser_verification_enabled=False,
        )
        settings.ensure_dirs()

        db = Database(settings.database_path)
        db.initialize()
        repos = Repositories(db)
        pipeline = Pipeline(repos, settings)

        target = resolve_public(base, allow_loopback=True, allow_explicit_port=True)
        print("pinned:", target.pinned_ip, target.pinned_url())
        fetched = asyncio_fetch(base, settings, max_bytes=200_000, allow_loopback=True, allow_explicit_port=True)
        print("fetched:", fetched.status, len(fetched.body), fetched.final_url)
        assert fetched.status == 200

        # Import canonical no-port URL (valid per rules)
        canonical = "http://slot.example.com/"

        from app.discovery.importer import Importer

        importer = Importer(repos, settings)
        tmp = root / "smoke.txt"
        tmp.write_text(
            canonical + "\nhttp://127.0.0.1:" + str(port) + "/\nftp://bad.test/x\n",
            encoding="utf-8",
        )
        prev = importer.preview_file(tmp, source_name="smoke")
        print("preview:", prev.summary)
        commit = importer.commit(prev)
        print("commit:", commit.as_dict())
        assert commit.inserted == 1 and commit.invalid == 2

        candidates = repos.db.q("SELECT id, normalized_url, status FROM candidates")
        print("candidates:", candidates)

        # Point the valid candidate's fetch_url at the port fixture (verification only).
        [candidate_id] = [c["id"] for c in candidates if c["status"] != "INVALID"]
        repos.db.x("UPDATE candidates SET fetch_url = ? WHERE id = ?", (base + "/", candidate_id))

        def resolve_fixture(url: str, *, allow_loopback: bool):
            assert url == base + "/", f"unexpected fixture URL: {url}"
            return resolve_public(url, allow_loopback=allow_loopback, allow_explicit_port=True)

        verifier = VerificationEngine(repos, settings, evidence=pipeline.evidence, resolver=resolve_fixture)
        with patch.object(pipeline, "verifier", return_value=verifier):
            summary = asyncio.run(pipeline.verify_candidates([candidate_id]))
        print("verify:", summary.as_dict())
        assert summary.ok == 1, summary.as_dict()

        classify_summary = asyncio.run(pipeline.classify_candidates([candidate_id]))
        print("classify:", classify_summary.as_dict())
        assert classify_summary.by_category == {"ONLINE_GAMBLING": 1}

        res = repos.add_review(
            ReviewRequest(
                candidate_id=candidate_id, decision="APPROVE", reason="konten judi eksplisit", reviewer="smoke-test"
            )
        )
        print("review:", res)

        batches = pipeline.build_batches(size=20)
        print("batches:", batches)
        assert len(batches) == 1 and batches[0]["count"] == 1

        ex = pipeline.exporter()
        written = ex.export_all()
        print("exported:", written)

        integrity = EvidenceStore(settings, repos).verify_integrity()
        print("integrity:", integrity)
        assert integrity["ok"] and integrity["checked"] > 0

        httpd.shutdown()


def asyncio_fetch(url, settings, *, max_bytes, allow_loopback, allow_explicit_port):
    return asyncio.run(
        fetch_bytes(
            url,
            settings,
            max_bytes=max_bytes,
            allow_loopback=allow_loopback,
            allow_explicit_port=allow_explicit_port,
        )
    )


if __name__ == "__main__":
    main()

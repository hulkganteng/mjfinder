"""Smoke test: E2E against a controlled local fixture server (stdlib http.server).

Runs a small HTTP server on 127.0.0.1:port serving a gambling-ish page, then
exercises import -> verify -> classify -> review -> export batch.
Test-mode loopback is allowed; production refuses it.

Important: the validator accepts `slotgacor-id.com` (public .com TLD). The verifier
monkey-patches socket.getaddrinfo so that host resolves to the local fixture
server, allowing Stage-1 HTTP verification to succeed without any outbound
network access.
"""

from __future__ import annotations

import asyncio
import http.server
import socketserver
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.database import Database
from app.engine.evidence import EvidenceStore
from app.engine.pipeline import Pipeline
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
<p>Link alternatif: <a href="http://slotgacor-id.com/">slotgacor-id.com</a></p>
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
    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        print(f"fixture on {base}")

        settings = Settings(
            app_env="test",
            test_mode_allow_loopback=True,
            live_verification_enabled=True,
            live_discovery_enabled=True,
            database_path=Path("tests/tmp/smoke.db"),
            storage_root=Path("tests/tmp/storage"),
            output_root=Path("tests/tmp/output"),
            ai_enabled=False,
            browser_verification_enabled=False,
        )
        settings.ensure_dirs()

        db = Database(settings.database_path)
        db.initialize()
        repos = Repositories(db)
        pipeline = Pipeline(repos, settings)
        pipeline.settings = settings

        target = resolve_public(base, allow_loopback=True, allow_explicit_port=True)
        print("pinned:", target.pinned_ip, target.pinned_url())
        fetched = asyncio_fetch(base, settings, max_bytes=200_000, allow_loopback=True, allow_explicit_port=True)
        print("fetched:", fetched.status, len(fetched.body), fetched.final_url)
        assert fetched.status == 200

        # Import canonical no-port URL (valid per rules)
        canonical = "http://slotgacor-id.com/"

        from app.discovery.importer import Importer

        importer = Importer(repos, settings)
        tmp = Path("tests/tmp/smoke.txt")
        tmp.write_text(
            canonical + "\nhttp://127.0.0.1:" + str(port) + "/\nftp://bad.test/x\n",
            encoding="utf-8",
        )
        prev = importer.preview_file(tmp, source_name="smoke")
        print("preview:", prev.summary)
        commit = importer.commit(prev)
        print("commit:", commit.as_dict())

        candidates = repos.db.q("SELECT id, normalized_url, status FROM candidates")
        print("candidates:", candidates)

        # Point the valid candidate's fetch_url at the port fixture (verification only).
        valid = [c for c in candidates if c["status"] != "INVALID"]
        if valid:
            repos.db.x(
                "UPDATE candidates SET fetch_url = ? WHERE id = ?",
                (base + "/", valid[0]["id"]),
            )

        import asyncio

        # Monkey-patch socket.getaddrinfo so slotgacor-id.com resolves to 127.0.0.1:port
        import socket as sock
        real_getaddrinfo = sock.getaddrinfo
        def patched_getaddrinfo(host, port, *args, **kwargs):
            if host == "slotgacor-id.com":
                return [(sock.AF_INET, sock.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
            return real_getaddrinfo(host, port, *args, **kwargs)
        sock.getaddrinfo = patched_getaddrinfo

        summary = asyncio.run(
            pipeline.verify_candidates([c["id"] for c in candidates if c["status"] != "INVALID"])
        )
        print("verify:", summary.as_dict())

        sock.getaddrinfo = real_getaddrinfo

        classify_summary = asyncio.run(
            pipeline.classify_candidates(
                [c["id"] for c in candidates if c["status"] != "INVALID"], use_ai=False
            )
        )
        print("classify:", classify_summary.as_dict())

        approved_id = candidates[0]["id"]
        res = repos.add_review(
            ReviewRequest(
                candidate_id=approved_id, decision="APPROVE", reason="konten judi eksplisit", reviewer="smoke-test"
            )
        )
        print("review:", res)

        batches = pipeline.build_batches(size=20)
        print("batches:", batches)

        ex = pipeline.exporter()
        written = ex.export_all()
        print("exported:", written)

        integrity = EvidenceStore(settings, repos).verify_integrity()
        print("integrity:", integrity)

        httpd.shutdown()


def asyncio_fetch(url, settings, *, max_bytes, allow_loopback, allow_explicit_port):
    import asyncio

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
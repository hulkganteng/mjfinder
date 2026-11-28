# JudolWatch Scanner

**Defensive OSINT tool untuk hackathon IMPHNEN Berantas Web Ilegal di Indo.**

> **Status**: MVP verified (Fase 0–4 done). Production-ready untuk mengelola kandidat URL, normalisasi, validasi, dedup, verifikasi aman, klasifikasi, review, batch export, dan pencatatan hasil resmi.

---

## Quick Start

```bash
# 1. Clone & setup
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

# 2. Inisialisasi database & direktori
python main.py init

# 3. Impor daftar URL (satu per baris)
python main.py import --file daftar.txt --source manual-import

# 4. (Opsional) Aktifkan live verification — HANYA setelah security gate diverifikasi
# LIVE_VERIFICATION_ENABLED=true python main.py verify --limit 100

# 5. Klasifikasi otomatis (Layer 1 rules; Layer 2 AI butuh API key)
python main.py classify --limit 200

# 6. Review manual kandidat pending
python main.py review

# 7. Buat batch submission (maks 20 per batch, sesuai aturan resmi)
python main.py export-batches --size 20

# 8. Catat hasil resmi panitia
python main.py official-result <CANDIDATE_ID> VALID --entry-id "..."

# 9. Jalankan web UI lokal (localhost only)
python main.py serve
```

---

## Arsitektur

```
judolwatch/
├── app/
│   ├── cli.py                 # Typer CLI dengan Rich progress
│   ├── config.py              # Config layer (JSON + env)
│   ├── database.py            # SQLite WAL, transaksi pendek
│   ├── repository.py          # Data access layer (SQL di sini)
│   ├── models.py              # Pydantic + dataclasses
│   ├── constants.py           # Enum, policy version, asumsi
│   ├── timeutil.py            # WIB/UTC handling
│   ├── logging_setup.py       # Structured logging + redaction
│   ├── engine/
│   │   ├── normalizer.py      # URL canonicalisasi (fixed bugs legacy)
│   │   ├── validator.py       # Validasi ketat (port, IP, localhost, dsb)
│   │   ├── extractor.py       # Ekstraksi URL dari teks/HTML/JSON/CSV
│   │   ├── deduplicator.py    # Exact + related-content (non-auto-merge)
│   │   ├── verifier.py        # HTTPX + Playwright (isolated)
│   │   ├── classifier.py      # Rule-based (Layer 1)
│   │   ├── evidence.py        # SHA-256 evidence store
│   │   ├── exporter.py        # CSV/TXT/JSON + batch manifest
│   │   └── pipeline.py        # Orchestration
│   ├── ai/
│   │   ├── base.py            # AIClassifier, providers factory
│   │   ├── openai_provider.py
│   │   ├── deepseek_provider.py
│   │   └── ollama_provider.py
│   ├── security/
│   │   ├── ssrf.py            # DNS pinning, IP policy, redirect revalidation
│   │   ├── browser_isolation.py
│   │   └── safe_http.py       # Safe fetch untuk dataset
│   ├── jobs/
│   │   └── queue.py           # Atomic claim, lease, recovery
│   └── web/
│       ├── main.py            # FastAPI + Jinja2 + HTMX
│       ├── templates/         # Dashboard, Discovery, Registry, Review, Export
│       └── static/            # CSS/JS
├── config/
│   ├── settings.json          # Non-secret defaults
│   ├── sources.json           # Discovery adapters
│   ├── search_topics.json     # Kueri topik
│   └── classification_rules.json
├── storage/                   # Private, non-public
│   ├── evidence/              # Per-candidate: text, screenshot, metadata
│   ├── datasets/
│   ├── logs/
│   └── imports/
├── output/                    # Export CSV/TXT/JSON + batch files
├── scripts/                   # Benchmark, smoke test, backup/restore
├── deployment/
│   ├── systemd/
│   └── nginx/
├── main.py                    # Entry point CLI
├── requirements.txt
├── .env.example
├── pytest.ini
├── planing.md                 # This project's roadmap
└── README.md                  # (this file)
```

---

## Fitur Utama

| Fitur | Deskripsi |
|-------|-----------|
| **Normalisasi URL** | Sesuai aturan resmi: hapus http/https, www., uppercase domain, query, fragment, trailing slash; path case-sensitive; subdomain distinct. Bug legacy (`a@b → b`, `?x=a:b` ditolak sebagai port) sudah diperbaiki. |
| **Validasi ketat** | ≤300 char, tanpa port/kredensial/IP/localhost, TLD valid, no control char/backslash. |
| **Import aman** | Preview → commit transaksional; idempotent; metadata legacy (`terverifikasi`, `sudah_disubmit`) **tidak** jadi approval; baris template dilewati. |
| **Duplikasi** | Exact canonical (DB unique constraint); related-content (content hash, redirect target, title similarity) dilaporkan **tanpa** auto-merge. |
| **Verifikasi aman** | Stage 1: HTTPX (size cap, per-host rate limit, manual redirect revalidation). Stage 2: Playwright isolasi (DNS pinning, subresource abort). Default **disabled**. |
| **Klasifikasi** | Layer 1: rule-based berbobot + negative indicators (berita, pemerintah, anti-judi). Layer 2: AI (OpenAI/DeepSeek/Ollama) — JSON schema validation, cache, budget, force-human-review. |
| **Evidence** | SHA-256 manifest, private dirs, tidak render HTML aktif. |
| **Review** | APPROVE/REJECT/RECHECK/MARK_UNCERTAIN; AI tidak bisa approve sendirian. |
| **Batch submission** | Maks 20 URL/batch; formula-safe CSV; manifest JSON; copy-to-clipboard. |
| **Official tracker** | Hanya entri resmi `VALID` dihitung poin; `NOT_SUBMITTED/PENDING/VALID/DUPLICATE/REJECTED`. |
| **Web UI** | 5 halaman: Dashboard, Discovery, Registry, Review, Export. Dark mode, localhost only. |

---

## Keamanan

- **Semua fitur live OFF secara default** (`LIVE_DISCOVERY_ENABLED=false`, `LIVE_VERIFICATION_ENABLED=false`, `BROWSER_VERIFICATION_ENABLED=false`, `AI_ENABLED=false`).
- SSRF protection: IP policy (private/loopback/link-local/CGNAT/metadata/NAT64 blocked), DNS pinning, per-hop redirect revalidation, socket pinning.
- Browser isolation: ephemeral context, DNS pinning via `host-resolver-rules`, subresource abort, no downloads/permissions.
- Formula injection protection: CSV cells prefixed with `'`.
- Secrets hanya via `.env` (tidak di-log, diredaksikan di export).

---

## Konfigurasi

Salin `.env.example` ke `.env` dan isi:

```bash
APP_ENV=production
LIVE_VERIFICATION_ENABLED=true      # HANYA setelah security gate diverifikasi
BROWSER_VERIFICATION_ENABLED=true
AI_ENABLED=true
AI_PROVIDER=deepseek                # openai | deepseek | ollama
AI_MODEL=deepseek-chat
AI_API_KEY=sk-...
GOOGLE_API_KEY=...                  # untuk Google CSE
GOOGLE_CX=...
```

File konfigurasi non-secret: `config/settings.json`, `config/sources.json`, `config/search_topics.json`, `config/classification_rules.json`.

---

## Tes

```bash
# Semua tes (185+)
pytest -q

# Khusus klasifikasi
pytest tests/test_classifier.py -q

# Khusus impor & batch
pytest tests/test_importer.py tests/test_batch_and_official.py -q

# Security (SSRF, redirect)
pytest tests/test_ssrf.py -q

# E2E smoke test (local fixture server)
python scripts/smoke_test.py
```

---

## Deploy (Production)

```bash
# 1. Copy ke server
rsync -av --exclude=.venv --exclude=storage --exclude=output . user@server:/opt/judolwatch/

# 2. Setup venv & deps
cd /opt/judolwatch
python -m venv .venv
./.venv/bin/pip install -r requirements.txt

# 3. Inisialisasi DB
./.venv/bin/python main.py init

# 4. Copy systemd & nginx
sudo cp deployment/systemd/judolwatch.service /etc/systemd/system/
sudo cp deployment/nginx/judolwatch.conf /etc/nginx/sites-available/
sudo ln -s /etc/nginx/sites-available/judolwatch.conf /etc/nginx/sites-enabled/
sudo systemctl daemon-reload
sudo systemctl enable --now judolwatch
sudo systemctl reload nginx

# 5. User & permissions
sudo useradd -r -s /bin/false -d /opt/judolwatch judolwatch
sudo chown -R judolwatch:judolwatch /opt/judolwatch
sudo chmod 750 /opt/judolwatch/storage /opt/judolwatch/output
```

---

## Limitasi & Known Issues

- **Format formulir resmi**: aturan tidak menegaskan apakah bentuk `tokobudi.id/produk` (canonical) atau `https://tokobudi.id/produk` (original) yang diketik ke form. Default `canonical`; periksa preview form resmi sebelum submit.
- **Batch size & jeda**: angka 20/3s diambil dari FAQ widget, bukan halaman aturan publik. Verifikasi sebelum submit massal.
- **Live features OFF by design**: butuh `.env` + security gate untuk `LIVE_*_ENABLED=true` dan `AI_ENABLED=true`.
- **AI classification**: butuh API key valid; fallback ke rule-based otomatis.
- **Benchmark**: impor 1k baris ~21 detik (transaksi per-baris); connection pooling bisa mempercepat.

---

## Lisensi

Proyek internal untuk IMPHNEN hackathon. Tidak untuk redistribusi komersial.#   m j f i n d e r  
 
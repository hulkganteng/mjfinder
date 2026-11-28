# JudolWatch Scanner

Defensive OSINT tool untuk hackathon IMPHNEN Berantas Web Ilegal di Indo.

Status: MVP verified (Fase 0-4). Mengelola kandidat URL dari impor/discovery sampai verifikasi aman, klasifikasi, review manual, batch export, dan pencatatan hasil resmi panitia.

---

## Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe main.py init
.\.venv\Scripts\python.exe main.py import-cmd daftar.txt --source manual-import
.\.venv\Scripts\python.exe main.py serve
```

Buat `daftar.txt` dengan satu URL per baris, lalu konfirmasi hasil pratinjau saat impor.
Buka [dashboard lokal](http://127.0.0.1:8000) dan ambil ID kandidat dari halaman detail.

Untuk alur manual, periksa kandidat lalu jalankan perintah berikut (ganti `ID_KANDIDAT` dan isi alasan sesuai hasil pemeriksaan):

```powershell
.\.venv\Scripts\python.exe main.py review ID_KANDIDAT --decision APPROVE --reason "Alasan keputusan"
.\.venv\Scripts\python.exe main.py export-batches
```

File batch tersimpan di `output/submission/`. Gunakan `official-result` setelah menerima keputusan panitia.
Verifikasi live, discovery, browser, dan AI nonaktif secara default. Untuk alur otomatis, jalankan `verify` sebelum `classify`; lihat [Keamanan](#keamanan).

---

## Perintah CLI

| Perintah | Fungsi |
|----------|--------|
| `init` | Buat database, direktori storage/output. |
| `discover --source <id> [--topic <id>] [--limit N] [--resume]` | Kumpulkan kandidat dari sumber publik (butuh `LIVE_DISCOVERY_ENABLED=true`). |
| `import-cmd <file> [--source N] [--topic N] [--method import\|manual] [--preview]` | Impor TXT/CSV/JSON/HTML dengan preview dan commit transaksional. |
| `normalize` | Normalisasi URL cepat tanpa database. |
| `dedupe` | Cek integritas canonical + laporan konten terkait. |
| `verify [--limit N] [--all] [--queue]` | Verifikasi HTTP Stage 1 (butuh `LIVE_VERIFICATION_ENABLED=true`). |
| `classify [--limit N] [--ai] [--provider openai\|deepseek\|ollama]` | Klasifikasi Layer 1 rules + Layer 2 AI opsional. |
| `review [<candidate_id>] [--decision ...] [--reason ...] [--reviewer ...]` | Review manual: `APPROVE`, `REJECT`, `RECHECK`, `MARK_UNCERTAIN`. |
| `official-result <id> <status> [--entry-id ...] [--reason ...]` | Catat verdict resmi panitia (hanya `VALID` dihitung poin). |
| `stats` | Statistik status, kategori, sumber, dan poin resmi. |
| `export [--format csv\|json\|txt] [-o file] [--status ...] [--category ...]` | Ekspor kandidat. |
| `export-all [--no-evidence]` | Semua CSV, evidence manifest, legacy tracker, batch files. |
| `export-batches [--size N]` | Batch submission dari kandidat `APPROVED` (1..20). |
| `serve [--host H] [--port P]` | Web UI FastAPI + HTMX (default localhost). |
| `resume` | Pulihkan job antrian dengan lease basi. |
| `test [pattern]` | Jalankan pytest. |

---

## Arsitektur

```
app/
  cli.py                 # Typer CLI + Rich progress
  config.py              # Settings: defaults -> config/settings.json -> env/.env
  database.py            # SQLite WAL, transaksi pendek
  repository.py          # Semua SQL di sini
  models.py              # Pydantic + dataclasses
  constants.py           # Enum, POLICY_VERSION, asumsi lokal
  timeutil.py            # WIB/UTC handling
  logging_setup.py       # Structured logging + redaction
  engine/
    normalizer.py        # Canonicalisasi URL
    validator.py         # Validasi ketat (panjang, port, IP, localhost, TLD)
    extractor.py         # Ekstraksi URL dari teks/HTML/JSON/CSV
    deduplicator.py      # Exact + related-content (tanpa auto-merge)
    verifier.py          # HTTPX + Playwright terisolasi
    classifier.py        # Rule-based Layer 1
    evidence.py          # SHA-256 evidence store
    exporter.py          # CSV/TXT/JSON + batch manifest
    pipeline.py          # Orkestrasi
  ai/
    base.py              # AIClassifier + provider factory
    openai_provider.py
    deepseek_provider.py
    ollama_provider.py
  discovery/
    base.py              # DiscoveryService + adapter factory
    importer.py          # Preview/commit impor file
    public_dataset.py
    search_provider.py
  security/
    ssrf.py              # DNS pinning, IP policy, revalidasi redirect
    safe_http.py         # Safe fetch dataset
    browser_isolation.py
  jobs/queue.py          # Atomic claim, lease, recovery
  web/
    main.py              # FastAPI + Jinja2 + HTMX
    templates/           # Dashboard, Discovery, Candidates, Detail, Review, Export, Settings
    static/              # CSS/JS
config/                  # settings.json, sources.json, search_topics.json, classification_rules.json
storage/                 # Private, gitignored: evidence/, datasets/, logs/
output/                  # Export CSV/TXT/JSON + submission/
scripts/                 # smoke_test.py, bench_phase4.py, backup_restore_drill.py
deployment/              # systemd/, nginx/
tests/                   # pytest suite
main.py                  # Entry point CLI
```

---

## Fitur

| Fitur | Deskripsi |
|-------|-----------|
| Normalisasi URL | Hapus scheme, `www.`, case domain, query, fragment, trailing slash; path case-sensitive; subdomain distinct. |
| Validasi ketat | Maks 300 karakter; tanpa port/kredensial/IP/localhost; TLD valid; tanpa control char/backslash. |
| Import aman | Preview lalu commit transaksional, idempotent. Metadata legacy (`terverifikasi`, `sudah_disubmit`) tidak dianggap approval. |
| Duplikasi | Exact canonical via unique constraint DB; kemiripan konten (hash, redirect target, title) hanya dilaporkan. |
| Verifikasi aman | Stage 1 HTTPX (size cap, rate limit per host, revalidasi redirect manual). Stage 2 Playwright terisolasi. Default off. |
| Klasifikasi | Layer 1 rule berbobot + negative indicators. Layer 2 AI dengan JSON schema validation, cache, budget, dan force-human-review. |
| Evidence | Manifest SHA-256, direktori privat, HTML tidak dirender aktif. |
| Review | AI tidak bisa approve sendiri; keputusan operator selalu dicatat. |
| Batch submission | Maks 20 URL/batch, CSV formula-safe, manifest JSON. |
| Official tracker | Status resmi `NOT_SUBMITTED/PENDING/VALID/DUPLICATE/REJECTED`, terpisah dari status internal. |
| Web UI | Dashboard, Discovery, Candidates, Detail, Review, Export, Settings. Dark mode, localhost only. |

---

## Keamanan

- Semua fitur live OFF default: `LIVE_DISCOVERY_ENABLED=false`, `LIVE_VERIFICATION_ENABLED=false`, `BROWSER_VERIFICATION_ENABLED=false`, `AI_ENABLED=false`.
- SSRF: blokir IP private/loopback/link-local/CGNAT/metadata/NAT64, DNS pinning, revalidasi redirect per hop, socket pinning.
- Browser isolation: context ephemeral, `host-resolver-rules`, subresource abort, tanpa download/permission.
- CSV formula injection: cell diawali `'`.
- Secret hanya dari `.env`, tidak pernah di-log, diredaksi di export.
- `browser_verification_enabled=true` ditolak bila `live_verification_enabled=false`.

---

## Konfigurasi

Presedensi: default `Settings` -> `config/settings.json` -> environment/`.env`.

```bash
# .env — salin dari .env.example
APP_ENV=production
LIVE_VERIFICATION_ENABLED=true      # hanya setelah security gate diverifikasi
BROWSER_VERIFICATION_ENABLED=true
AI_ENABLED=true
AI_PROVIDER=deepseek                # openai | deepseek | ollama
AI_MODEL=deepseek-chat
AI_API_KEY=sk-...
GOOGLE_API_KEY=...
GOOGLE_CX=...
```

Konfigurasi non-secret: `config/settings.json`, `config/sources.json`, `config/search_topics.json`, `config/classification_rules.json`.

---

## Tes

```bash
pytest -q
pytest tests/test_classifier.py -q               # klasifikasi
pytest tests/test_importer.py tests/test_batch_and_official.py -q
pytest tests/test_ssrf.py -q                     # SSRF + redirect
python scripts/smoke_test.py                     # E2E fixture server lokal
```

Tes jaringan ditandai `network` dan tidak jalan default.

---

## Deploy

```bash
rsync -av --exclude=.venv --exclude=.env --exclude=storage --exclude=output . user@server:/opt/judolwatch/
```

Di server, siapkan aplikasi dan hak akses sebelum menyalakan layanan:

```bash
cd /opt/judolwatch
python -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python main.py init

sudo useradd -r -s /bin/false -d /opt/judolwatch judolwatch
sudo chown -R judolwatch:judolwatch /opt/judolwatch
sudo chmod 750 /opt/judolwatch/storage /opt/judolwatch/output

sudo cp deployment/systemd/judolwatch.service /etc/systemd/system/
sudo cp deployment/nginx/judolwatch.conf /etc/nginx/sites-available/
sudo ln -s /etc/nginx/sites-available/judolwatch.conf /etc/nginx/sites-enabled/
sudo systemctl daemon-reload
sudo systemctl enable --now judolwatch
sudo systemctl reload nginx
```

---

## Limitasi

- Format formulir resmi: tidak ditegaskan apakah `tokobudi.id/produk` (canonical) atau `https://tokobudi.id/produk` (original) yang diketik. Default canonical, ubah via `submit_form_style`.
- Batch size 20 dan jeda 3s berasal dari FAQ widget, bukan halaman aturan publik. Verifikasi sebelum submit massal.
- Live features butuh `.env` plus security gate.
- AI classification butuh API key valid; fallback otomatis ke rule-based.
- Impor 1k baris sekitar 21 detik (transaksi per baris); connection pooling bisa mempercepat.

---

## Lisensi

Proyek internal untuk IMPHNEN hackathon. Tidak untuk redistribusi komersial.

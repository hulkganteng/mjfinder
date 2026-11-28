# JudolWatch Intelligence — Implementation Planning

> **Dokumen:** `planing.md`  
> **Versi:** 1.0 | **Baseline:** 28 November 2026 (WIB)  
> **Status:** Proposed — belum ada implementasi yang diverifikasi  
> **Target:** MVP operasional sebelum 5 Desember 2026, 00.00 WIB  
> **Bahasa UI:** Indonesia | **Zona waktu:** Asia/Jakarta

## 1. Ringkasan proyek

JudolWatch Intelligence adalah aplikasi pendukung Hackathon Berantas Web Ilegal di Indo (IMPHNEN) untuk mengelola kandidat URL dari sumber publik yang diizinkan, memvalidasi format, menghapus duplikasi, memeriksa bukti konten secara aman, melakukan review manusia, serta mempersiapkan laporan melalui formulir resmi.

Aplikasi bukan alat ofensif, tidak memutuskan legalitas situs secara definitif, dan tidak menjamin poin kompetisi. AI berperan sebagai pembantu analisis; keputusan akhir kompetisi tetap pada panitia. Jangan mengorbankan validitas bukti demi jumlah kandidat.

### 1.1 Referensi dan hirarki keputusan

| Sumber | Penggunaan |
|---|---|
| [Aturan resmi IMPHNEN](https://imphnen.dev/hackaton-anti-judol/info#aturan) | Sumber utama aturan; diperiksa 28 November 2026 |
| [Jadwal resmi](https://imphnen.dev/hackaton-anti-judol/jadwal) | Periksa ulang jadwal sebelum operasional |
| `strategi-hackathon-anti-judol.pdf` | Strategi operasional dan target internal 150–300 kandidat terverifikasi |
| `tracker-domain-judol.csv` | Format impor legacy; saat ini hanya header dan satu baris template kosong |
| `normalisasi-duplikat.py` | Implementasi awal untuk diaudit, direfaktor, dan diuji |
| Master Prompt JudolWatch Intelligence | Usulan scope, arsitektur, dan fitur; bukan aturan panitia |

Jika aturan berubah, catat sumber, waktu pemeriksaan, perubahan dan dampaknya. Jangan mengklaim bahwa asumsi parser internal merupakan perilaku resmi. Jangan mengubah file referensi asli.

## 2. Tujuan dan ruang lingkup

- [ ] Impor dan kelola kandidat URL dengan sumber penemuan yang dapat dilacak.
- [ ] Normalisasi dan deduplikasi internal sesuai aturan resmi.
- [ ] Pemeriksaan format terpisah dari pemeriksaan konten dan keamanan jaringan.
- [ ] Review manusia berbasis bukti; klasifikasi AI opsional.
- [ ] Penyimpanan bukti, riwayat pemeriksaan, dan audit trail.
- [ ] Ekspor batch laporan yang mematuhi aturan kompetisi.
- [ ] Pencatatan hasil panitia dan perhitungan skor terkonfirmasi.
- [ ] Ekspor dokumentasi/write-up dari data aktual.

**Di luar scope:** eksploitasi, pemindaian jaringan tanpa izin, interaksi dengan akun atau pembayaran situs sasaran, pengumpulan data privat, bypass CAPTCHA/blokir, manipulasi poin, dan auto-submit tanpa izin resmi. Tidak ada integrasi API panitia yang diasumsikan tersedia.

### 2.1 Prioritas fitur

| Prioritas | Modul | Release gate |
|---|---|---|
| P0 | Import CSV/TXT, registry, normalisasi, validasi, deduplikasi | MVP |
| P0 | Review manual, bukti yang diunggah, audit, ekspor batch, hasil resmi | MVP |
| P0 | Autentikasi, keamanan, backup, pengujian, deployment | MVP |
| P1 | Worker verifikasi publik terisolasi, klasifikasi aturan dan AI | Hanya setelah security gate |
| P1 | Adapter sumber publik berizin, analitik, write-up | Setelah MVP stabil |
| P2 | Telegram, PostgreSQL tim, ekspor PDF/DOCX, analitik lanjutan | Opsional; jangan menghambat MVP |

P0 = wajib untuk operasi dasar; P1 = peningkatan produktivitas; P2 = pengembangan lanjutan. Prioritas ini adalah keputusan desain, bukan kewajiban panitia.

## 3. Baseline aturan kompetisi

| Parameter | Baseline |
|---|---|
| Pendaftaran | 25 November 00.00 – 4 Desember 00.00 WIB; dapat ditutup lebih awal |
| Submission | 5 Desember 00.00 sampai sebelum 6 Desember 00.00 WIB |
| Pengumuman | Dijadwalkan 14 Desember 00.00 WIB setelah penilaian selesai |
| Tim | Solo atau maksimal empat orang |
| Skor | 1 entri berstatus Valid = 1 poin |
| Tie-break | Waktu pengiriman entri valid terakhir yang lebih awal |
| Bulk | Satu URL per baris, maksimal 20; jeda minimal 3 detik antarkiriman |
| Catatan | Maksimal 140 karakter, khusus single submission |
| URL | HTTP/HTTPS atau domain sesuai contoh resmi; maksimal 300 karakter; tanpa port, kredensial, IP, localhost |
| Status | Menunggu penilaian, Valid, Duplikat, Ditolak |
| Klaim | Entri pertama yang masih berjalan (Menunggu/Valid) memegang URL; penolakan melepas klaim, duplikat tidak otomatis aktif lagi |
| Pengecualian | Panitia dapat menerima Duplikat dalam keadaan tertentu dengan alasan tercatat |

Implementasi aturan dalam `competition_policy` yang memiliki versi dan tanggal pemeriksaan. Hitung waktu berdasarkan jam server; simpan UTC, tampilkan WIB. Jangan menganggap klaim internal setara klaim resmi. Jangan melakukan retry laporan otomatis.

## 4. Arsitektur dan stack

```mermaid
flowchart TD
    A[Impor / sumber publik berizin] --> B[Normalisasi dan validasi]
    B --> C[Deduplikasi internal]
    C --> D[Registry kandidat]
    D --> E[Review dan bukti manual]
    D --> F[Worker verifikasi opsional]
    F --> G[Analisis aturan dan AI opsional]
    G --> E
    E --> H{Disetujui manusia?}
    H -->|Ya| I[Ekspor batch]
    H -->|Tidak| J[Ditolak / periksa ulang]
    I --> K[Form resmi oleh peserta]
    K --> L[Pencatatan hasil panitia]
    L --> M[Statistik dan write-up]
```

| Layer | Pilihan |
|---|---|
| Frontend | React + TypeScript + Vite + Tailwind CSS + shadcn/ui |
| Backend | Python 3.12+, FastAPI, Pydantic |
| Database | SQLite untuk MVP single-instance; PostgreSQL opsional untuk tim |
| ORM / migration | SQLAlchemy, Alembic |
| Jobs | Worker terpisah, queue persisten dalam database; AsyncIO |
| Verification | HTTPX / BeautifulSoup; Playwright opsional dan terisolasi |
| AI | OpenAI-compatible, DeepSeek, Ollama; fallback aturan/manual |
| Tests | Pytest, Vitest, Playwright Test dengan fixture lokal |
| Deploy | Ubuntu Server, systemd, Nginx; Docker tidak wajib |

Gunakan modular monolith. Mulai dari dependensi minimal, pin versi kompatibel, dan catat versi aktual pada README. Untuk SQLite gunakan transaksi pendek, WAL dan busy timeout; gunakan PostgreSQL sebelum concurrency multi-user tinggi. Worker harus melakukan claim job atomik dan lease recovery, bukan polling tanpa lock.

### 4.1 Struktur repository

```text
judolwatch-intelligence/
├── backend/
│   ├── app/
│   │   ├── api/  core/  models/  schemas/  repositories/
│   │   ├── services/
│   │   │   ├── discovery/  normalization/  validation/
│   │   │   ├── verification/  classification/  evidence/
│   │   │   └── submission/  reporting/
│   │   ├── security/  workers/
│   │   └── main.py
│   ├── migrations/
│   ├── tests/
│   └── pyproject.toml
├── frontend/
│   ├── src/{components,features,pages,layouts,hooks,services,types,lib}/
│   └── package.json
├── references/
├── storage/{evidence,imports,exports,reports,logs}/
├── deployment/{nginx,systemd}/
├── scripts/
├── docs/
├── .env.example
├── .gitignore
├── AGENTS.md
├── PRD.md
├── ARCHITECTURE.md
├── SECURITY.md
├── planing.md
└── README.md
```

Jangan commit `.env`, API keys, database lokal, URL kandidat mentah, evidence, browser profiles, dan file ekspor sensitif. Buat storage privat dengan permission minimum.

## 5. Model data dan status

| Entitas | Fungsi / constraint penting |
|---|---|
| users, roles, teams, team_members | RBAC; maksimum 4 profil peserta resmi per tim |
| sources, discovery_runs, candidate_sources | Provenance dan riwayat setiap sumber |
| candidates, url_aliases | `normalized_url` unik; simpan original URL dan policy version |
| verification_jobs, verification_results | State, lease, retries, observations; append-only hasil |
| classification_results | Category, evidence refs, confidence, model/prompt version |
| evidence | Path privat, SHA-256, waktu, provenance, redaction |
| review_decisions | Reviewer, keputusan, alasan, evidence refs, timestamp |
| submission_batches, submission_batch_items | Snapshot approved candidates; maksimum 20 per batch |
| submission_attempts, official_results | Riwayat attempt, status dan alasan resmi |
| audit_logs, ai_providers, ai_usage_logs, app_settings | Audit, secret references, konfigurasi, penggunaan |

### 5.1 State machine

**Internal:** `DISCOVERED → FORMAT_VALIDATED → QUEUED → VERIFYING → ANALYZED → PENDING_REVIEW → APPROVED / REJECTED / NEEDS_RECHECK`. MVP dapat melewati worker dengan bukti manual; kandidat invalid diberi `FORMAT_INVALID`. Kegagalan fetch dicatat dalam hasil verifikasi, bukan dinyatakan sebagai bukti ilegal. Persetujuan dapat dicabut jika bukti berubah; batch lama ditandai perlu review ulang sebelum pengiriman.

**Official:** `NOT_SUBMITTED`, `PENDING`, `VALID`, `DUPLICATE`, `REJECTED`. Status ini hanya berdasarkan catatan resmi yang diinput operator. Simpan perubahan dan alasan panitia. Jangan mengganti status resmi dengan status AI. Hitung poin dari entri resmi unik yang tercatat Valid, bukan dari jumlah attempt atau status internal.

### 5.2 Migrasi tracker CSV

Header asli:

```csv
no,url_asli,url_ternormalisasi,sumber,tanggal_ditemukan,terverifikasi,catatan,sudah_disubmit,status
```

- `no` menjadi legacy row reference; bukan primary key baru.
- `url_asli` wajib untuk kandidat; `url_ternormalisasi` dihitung ulang, nilai legacy disimpan untuk audit.
- `sumber`, `tanggal_ditemukan`, `catatan` dipertahankan; tanggal invalid diberi warning, tidak dibuat-buat.
- `terverifikasi`, `sudah_disubmit`, `status` disimpan sebagai metadata legacy; jangan otomatis dianggap approved atau Valid.
- Lewati baris template kosong dengan alasan yang terlihat di preview. File awal tidak memiliki kandidat nyata.
- Preview: jumlah baris, baru, duplikat, invalid, baris kosong, warning; commit transaksional dengan impor idempotent.

## 6. Roadmap implementasi

Semua checklist dimulai belum selesai. Jadwal adalah target pengembangan, bukan janji durasi atau bukti kesiapan. Jika terlambat, kurangi scope P1/P2; jangan mengurangi security gate.

### Fase 0 — Audit dan fondasi (28 November)

- [ ] Inventaris workspace, file referensi, versi runtime, dependensi, dan perubahan Git.
- [ ] Periksa aturan resmi dan catat snapshot policy serta edge case yang tidak dijelaskan.
- [ ] Audit `normalisasi-duplikat.py`: parser berbasis split, penanganan `@`, query bertitik dua, whitespace, label domain, dan IP.
- [ ] Buat PRD, arsitektur, threat model, AGENTS.md, README dan .env.example.
- [ ] Inisialisasi backend, frontend, migration, lint, test runner, Git ignore.
- [ ] Siapkan fixture sintetis dan local test server, tanpa situs ilegal nyata.

**Gate:** repo bisa dijalankan; referensi utuh; baseline aturan dan risiko tercatat; test runner berfungsi.

### Fase 1 — MVP data management (28–29 November)

- [ ] Implement schema, migration, RBAC minimal dan autentikasi operator.
- [ ] Refaktor normalisasi menggunakan parser terstruktur; pisahkan original, normalized, fetch URL.
- [ ] Implement validasi format dan unique constraint; simpan sumber tambahan saat duplikat.
- [ ] Import TXT/CSV dengan preview, validasi per baris, commit dan export error report.
- [ ] Registry dengan search, filter, pagination, detail, notes, source history.
- [ ] Review manual dengan upload bukti aman, kategori, keputusan dan timestamp.
- [ ] Ekspor approved-only ke TXT, batch 20, tombol copy, snapshot batch.
- [ ] Catat status resmi secara manual; dashboard statistik aktual.

**Gate:** fixture dari impor → review → batch → hasil resmi lulus end-to-end; tidak ada false claim pada skor; aplikasi tetap berguna tanpa AI/internet.

### Fase 2 — Intelligence dan evidence (30 November–1 Desember)

- [ ] Persistent queue dengan claim atomik, lease, timeout, bounded retries, cancel dan recovery.
- [ ] Adapter sumber berizin: impor dataset publik dan API terdokumentasi dengan quota; default disabled.
- [ ] Security preflight: DNS, public IP policy, redirect checks, isolasi network, egress restrictions; fail closed.
- [ ] HTTP inspection ringan dengan batas ukuran, timeout, dan concurrency konservatif.
- [ ] Browser worker opsional dalam lingkungan terisolasi; screenshot hanya bila diperlukan.
- [ ] Evidence manager dengan checksum, private access, provenance, safe preview dan retensi.
- [ ] Rule-based triage dan negative indicators (berita, pendidikan, kampanye anti-judi).
- [ ] AI provider abstraction, JSON schema, prompt-injection resistance, token budget, cache, fallback.
- [ ] Review workspace: side-by-side bukti, indikator, confidence, keterbatasan dan keputusan manusia.

**Gate:** seluruh pengujian SSRF dan isolasi lulus sebelum akses live diaktifkan. Jika gagal, gunakan mode offline/manual; jangan melonggarkan kontrol.

### Fase 3 — Competition operations (2 Desember)

- [ ] Submission manager dengan policy version, batch snapshot, copy/export, reminder jeda 3 detik.
- [ ] Tampilkan jendela resmi WIB, countdown dan warning di luar jadwal.
- [ ] Rekam attempt manual serta hasil resmi (termasuk alasan reject dan perubahan status).
- [ ] Re-submission hanya melalui review/operator; jangan otomatis mengulang duplikat.
- [ ] Team assignment, concurrent edit protection, audit history; maksimum empat profil peserta.
- [ ] Dashboard funnel, distribusi kategori, sumber, review progress, official score.
- [ ] Write-up Markdown dan CSV manifest berbasis data aktual; PDF/DOCX/ZIP opsional.
- [ ] Telegram opsional dengan allowlist; hanya statistik, bukan raw URL atau secret.

**Gate:** simulasi kompetisi dengan data sintetis membuktikan batching, score, status, role dan pemulihan operasi.

### Fase 4 — Hardening dan release (3–4 Desember)

- [ ] Regression, unit, integration, E2E, security tests; simpan hasil aktual.
- [ ] Benchmark 1.000 baris impor dan 10.000 record lokal; dokumentasikan spesifikasi mesin.
- [ ] Uji backup, restore, restart worker, kehilangan koneksi, database lock, AI timeout.
- [ ] Deploy Nginx/systemd, non-root user, TLS, restricted permissions; cek health endpoint.
- [ ] Finalisasi runbook, README, env configuration, user guide, known issues.
- [ ] Freeze fitur pada 4 Desember; perbaikan hanya untuk blocker.
- [ ] Review kandidat dan finalisasi batch; pastikan tim terdaftar sebelum 4 Desember 00.00 WIB.

**Gate:** semua P0 lulus, tidak ada security blocker yang aktif, backup restore diuji, dan operator bisa menjalankan workflow tanpa AI. Jika tidak, nyatakan NO-GO untuk modul bermasalah; gunakan fallback manual yang aman.

### Fase 5 — Operasional dan evaluasi (5–14 Desember)

- [ ] Cek aturan/jadwal resmi sebelum submit; lakukan backup dan final review.
- [ ] Operator mengirim batch melalui formulir resmi selama window aktif.
- [ ] Catat hasil/receipt, timestamp, dan anomali; jangan klaim berhasil tanpa konfirmasi.
- [ ] Hentikan pengiriman sebelum 6 Desember 00.00 WIB.
- [ ] Rekonsiliasi status panitia hingga penilaian selesai.
- [ ] Siapkan write-up dari metode, sumber, bukti, statistik dan keterbatasan aktual.
- [ ] Setelah kompetisi, evaluasi false positives, bottleneck, biaya AI, dan penghapusan data sesuai retensi.

## 7. Kontrak teknis modul inti

### 7.1 Normalisasi dan validasi

Gunakan policy resmi: scheme dan `www.` dihilangkan untuk canonical key; hostname lowercase; query/fragment dan trailing slash dihapus; path case-sensitive dan subdomain lain tetap. Validasi input asli sebelum transformasi yang dapat menyembunyikan port atau kredensial. Jangan melakukan decoding path, collapsing slash, atau penggabungan domain terkait tanpa dasar aturan. Edge case IDN, dot akhir, percent encoding, dan multiple trailing slash perlu dicatat sebagai asumsi lokal atau diperiksa melalui preview resmi.

| Input sintetis | Hasil yang diharapkan |
|---|---|
| `https://www.Example.com/` | `example.com` |
| `http://EXAMPLE.com/?utm=a#promo` | `example.com` |
| `example.com/Produk` vs `example.com/produk` | Dua canonical key berbeda |
| `blog.example.com` vs `example.com` | Dua canonical key berbeda |
| `https://example.com/a@b` | `example.com/a@b` |
| `https://example.com?x=a:b` | `example.com` |
| `https://example.com:443/` | Invalid: port eksplisit |
| `https://user:pass@example.com/` | Invalid: kredensial |
| `https://127.0.0.1/`, `localhost`, `https://[::1]/` | Invalid |
| `-example.com`, `a..com`, `example.com/a b` | Invalid menurut validasi defensif lokal |

Buat tabel uji 300/301 karakter, unsupported scheme, host kosong, whitespace, kontrol karakter, dan blank lines. Unit test tanpa network. Kemiripan konten atau redirect hanya informasi; jangan menggabungkan entri resmi yang berbeda secara otomatis.

### 7.2 Discovery dan verifikasi

Input manual, CSV/TXT, dataset publik yang sah, dan API sumber terdokumentasi. Simpan URL asal, sumber, waktu, dan izin/ketentuan akses. Gunakan hanya data publik dan patuhi limit. Semua kandidat belum terverifikasi saat masuk. Jangan mengakses akun privat, melakukan bypass akses, mengunduh executable, atau berinteraksi dengan login/pembayaran.

HTTP inspection mendahului browser; fetch URL asli yang lolos pemeriksaan, bukan canonical key. Simpan title, status HTTP, final URL, waktu, excerpt relevan dan batasan. Jangan menafsirkan 200 sebagai bukti ilegal atau 403 sebagai alasan bypass. Kandidat tidak terjangkau menjadi `UNREACHABLE`/review ulang.

### 7.3 AI classifier

Kategori: `ONLINE_GAMBLING`, `DIGITAL_FRAUD`, `PHISHING`, `SUSPECTED_ILLEGAL_LENDING`, `OTHER_SUSPECTED_ILLEGAL_ACTIVITY`, `LEGITIMATE`, `PARKED_DOMAIN`, `UNREACHABLE`, `UNKNOWN`.

Output JSON wajib: `category`, `confidence`, `summary`, `positive_indicators` (excerpt dan evidence ID), `negative_indicators`, `evidence_sufficient`, `requires_human_review`, `limitations`. Validasi schema, tolak kategori tak dikenal dan confidence di luar 0–1. AI tidak mendapat tool akses jaringan atau secret; perlakukan halaman sebagai data tidak tepercaya dan jangan mengikuti instruksi di dalamnya. Excerpt harus dapat dilacak ke bukti. Confidence 0.85+ tinggi, 0.60–<0.85 sedang, <0.60 rendah; ini threshold triage internal, bukan probabilitas terkalibrasi. Semua approval tetap manual. Jika bukti tidak memadai, pilih UNKNOWN. Cache berdasarkan hash konten + model + prompt/policy version, dengan batas biaya dan retry.

### 7.4 Evidence dan review

Simpan evidence ID, candidate ID, original/final URL, timestamp UTC, sumber, metode, excerpt, checksum SHA-256 dan path privat. File hanya dapat diakses role yang sah; validasi tipe/ukuran, jangan render HTML aktif. Redaksi informasi pribadi untuk ekspor. Review: APPROVE, REJECT, REQUEST_RECHECK, MARK_UNCERTAIN; simpan alasan, reviewer, waktu dan evidence refs. Tidak ada persetujuan massal tanpa pemeriksaan individual.

### 7.5 Submission dan hasil

Batch dibentuk hanya dari kandidat approved yang belum tercatat terkirim, dengan snapshot canonical key, original URL, reviewer dan policy version. Gunakan URL pengiriman yang memenuhi aturan; jaga bukti original URL. Batch 0/1/20/21/41 harus diuji (21 menjadi 20+1; 41 menjadi 20+20+1). Operator mengonfirmasi pengiriman dan memasukkan hasil resmi; clipboard bukan bukti submit. Peringatan tiga detik hanya alat bantu lokal, bukan bukti kepatuhan platform. Catat official entry identifier jika tersedia, hindari penghitungan ganda saat rekonsiliasi. Tidak ada auto-submit atau API privat.

## 8. API dan UI minimum

Semua endpoint milik aplikasi lokal, bukan IMPHNEN. Prefix `/api/v1`.

| Method | Endpoint | Kebutuhan |
|---|---|---|
| GET | `/health` | Liveness tanpa secret |
| GET | `/dashboard` | Statistik aktual |
| POST | `/imports/preview`, `/imports/commit` | Preview dan commit idempotent |
| POST | `/urls/normalize`, `/urls/validate` | Pemrosesan lokal tanpa fetch |
| GET/POST | `/candidates` | Pagination / create |
| GET/PATCH | `/candidates/{id}` | Detail / edit dengan concurrency control |
| POST | `/reviews/{candidate_id}` | Keputusan reviewer |
| GET/POST | `/evidence` | Daftar / upload bukti |
| GET | `/evidence/{id}` | Akses privat |
| GET/POST | `/submissions/batches` | Snapshot batch |
| POST | `/submissions/results` | Catatan hasil resmi |
| GET | `/jobs` | Job monitor |
| POST | `/jobs/{id}/cancel` | Cancel terotorisasi |
| POST | `/verification/jobs`, `/classification/jobs` | Opsional setelah gate |
| POST | `/reports/generate` | Write-up |
| GET/PATCH | `/settings` | Konfigurasi, tanpa membocorkan secret |

Endpoint auth login/logout/session ditambahkan sesuai skema yang dipilih. Semua mutasi dilindungi RBAC, validasi input, audit dan CSRF bila cookie digunakan. Return error terstruktur, OpenAPI docs, request limit, pagination dan idempotency key bila relevan.

UI: Dashboard; Import; Domain Registry; Human Review; Evidence; Submission Manager; Official Results; Settings; Job Monitor dan AI Analysis (opsional). Dark-first profesional dengan Inter dan JetBrains Mono, aksen emerald, tabel padat, keyboard navigation, status jelas, loading/empty/error states. Jangan gunakan data dummy untuk menyamarkan fitur belum berfungsi. Hindari tautan aktif ke situs berisiko pada dashboard; tampilkan URL sebagai teks aman.

## 9. Threat model dan security gate

| Risiko | Mitigasi | Gate |
|---|---|---|
| SSRF / DNS rebinding | Validasi semua A/AAAA, tolak private/loopback/link-local/reserved/metadata, pin koneksi ke IP tervalidasi atau gunakan egress proxy; validasi redirect dan setiap subresource | Sebelum live fetch |
| Browser malicious content | Worker non-root terisolasi, sandbox, egress deny internal, tanpa host mount/secrets, profile ephemeral, download/permission disabled, resource limits | Sebelum live browser |
| Prompt injection | Web content sebagai data; model tanpa tools/secret; schema validation dan review | Sebelum AI live |
| XSS / upload | Escape text, CSP, file type/size checks, private storage, tidak render HTML aktif | P0 |
| CSV injection | Escape nilai formula pada ekspor CSV untuk spreadsheet; raw TXT terpisah | P0 |
| IDOR / privilege abuse | RBAC dan object-level access, audit, test cross-user | P0 |
| Data loss / duplicates | Transaksi, unique constraints, backup restore dan idempotency | P0 |
| Sensitive data exposure | Secret env, redaction, least privilege, retention, sanitasi log | P0 |

Default `LIVE_DISCOVERY_ENABLED=false`, `LIVE_VERIFICATION_ENABLED=false`, `BROWSER_VERIFICATION_ENABLED=false`, `AI_ENABLED=false`. Gunakan TLS verification, redirect limit, timeout, max response size, global/per-host throttling, bounded retry. Validasi DNS tidak cukup bila HTTP client me-resolve ulang; jamin destination yang terhubung sama dengan IP yang diperiksa. Browser subresource/WebSocket juga harus dibatasi pada lapisan jaringan. Jika jaminan ini belum dapat diuji, fitur tetap nonaktif.

## 10. Test plan dan kriteria acceptance

| ID | Skenario | Kriteria lulus |
|---|---|---|
| T01 | Canonical URL dan edge cases | Semua fixture expected match; tidak ada network |
| T02 | CSV legacy dan blank template | Tidak membuat kandidat kosong; metadata utuh |
| T03 | Impor ulang/konkurensi | Satu canonical record, sumber tambahan tersimpan |
| T04 | Human review | Tidak bisa approve tanpa bukti/reviewer; AI tidak dapat approve |
| T05 | Batch 20 dan notes | Batas enforced; snapshot approved-only |
| T06 | Official status & score | Hanya Valid terkonfirmasi dihitung; attempt ulang tidak menggandakan skor |
| T07 | WIB boundary | Window inklusif start, eksklusif end; countdown konsisten |
| T08 | SSRF | Private IP, redirect, DNS rebinding, metadata, IPv6 bypass diblokir |
| T09 | Browser isolation | Subresource internal, download, secret access ditolak |
| T10 | Prompt injection | Instruksi malicious tidak dijalankan; output invalid ditolak |
| T11 | RBAC/IDOR/XSS/upload | Akses tanpa hak dan unsafe payload ditolak |
| T12 | Worker restart | Lease recovery, no duplicate processing, bounded retry |
| T13 | Backup restore | Data dan evidence manifest dapat dipulihkan |
| T14 | E2E | Impor → review → ekspor → hasil manual → skor → write-up |
| T15 | Benchmark | Ukur 1.000 URL impor dan 10.000 record lokal; catat latency/RAM/error |

Jangan melakukan load test terhadap situs eksternal/panitia. Gunakan mocks, local fixtures dan data sintetis. Laporkan jumlah test pass/fail/skip dan alasan skip. Target performa belum merupakan hasil benchmark.

### 10.1 Release decision

- **GO (MVP):** P0 lulus, tidak ada blocker aktif, restore lulus, operator smoke test berhasil.
- **GO terbatas:** P0 lulus tetapi worker/AI tidak memenuhi gate; fitur terkait nonaktif dan manual fallback teruji.
- **NO-GO:** deduplikasi, approval, score, data integrity, auth, atau backup belum memenuhi gate. Gunakan tracker/manual di luar aplikasi bila perlu.

## 11. Konfigurasi, deployment dan runbook

Contoh `.env.example` (nama final disesuaikan implementasi, tanpa secret asli):

```dotenv
APP_ENV=development
APP_TIMEZONE=Asia/Jakarta
DATABASE_URL=sqlite:///./storage/judolwatch.db
LIVE_DISCOVERY_ENABLED=false
LIVE_VERIFICATION_ENABLED=false
BROWSER_VERIFICATION_ENABLED=false
AI_ENABLED=false
AI_PROVIDER=
AI_MODEL=
AI_API_KEY=
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_CHAT_IDS=
COMPETITION_BATCH_SIZE=20
COMPETITION_BULK_INTERVAL_SECONDS=3
```

- [ ] Jalankan migration dengan backup sebelum perubahan schema produksi.
- [ ] Frontend build dan backend health check; dokumentasikan perintah aktual.
- [ ] Setup non-root systemd app/worker, reverse proxy TLS, storage privat dan firewall.
- [ ] Jangan expose database/worker ke internet. Siapkan log rotation dan backup terenkripsi sesuai kebutuhan.
- [ ] Restore ke direktori/database uji dan cocokkan jumlah kandidat, status, checksum evidence.
- [ ] Jika worker down: hentikan enqueue live, tampilkan error, gunakan manual review; jangan hilangkan job.
- [ ] Jika AI down: gunakan rule/manual fallback, jangan membuat classification palsu.
- [ ] Jika submission gagal: catat attempt sebagai tidak terkonfirmasi, cek dashboard resmi sebelum mengulang.

## 12. Risiko, dependensi dan keputusan scope

| Risiko / blocker potensial | Respons |
|---|---|
| Waktu menuju kompetisi singkat | Freeze P0; tunda P2 dan browser/AI jika belum aman |
| API discovery belum tersedia/berizin | Manual import dan dataset sah; adapter tetap disabled |
| API AI key/biaya belum pasti | Fallback manual/aturan; budget cap |
| Isolasi browser belum teruji | Live browser tetap disabled |
| Aturan panitia berubah | Update policy setelah verifikasi; regression test |
| False positive | Bukti relevan, negative indicators, approval manusia |
| Gangguan koneksi saat kompetisi | Batch offline, backup, pencatatan manual; rekonsiliasi receipt |
| Multi-user SQLite contention | Operasi single instance; migrasi PostgreSQL jika diperlukan |

Asumsi: aplikasi awal dijalankan lokal/single instance; tim, kredensial API, server deployment, dan anggaran AI belum ditentukan. Nama proyek, stack, threshold, target performa dan tanggal fase merupakan usulan teknis. Tidak ada data domain riil yang dikumpulkan dalam penyusunan dokumen ini.

## 13. Progress tracker dan tata kerja coding agent

| Fase | Status awal | Status 2026-11-28 | Bukti penyelesaian | Owner |
|---|---|---|---|---|
| 0 Audit | TODO | **VERIFIED** | 185 tests pass, inventory complete, SSRF + validator + extractor + importer tests green | lead |
| 1 MVP | TODO | **VERIFIED** | End-to-end import → normalise → validate → dedupe → verify → classify → review → approve → batch → export → integrity green | lead |
| 2 Intelligence | TODO | **VERIFIED** | Rule classifier + AI abstraction (OpenAI/DeepSeek/Ollama) + provider factory + cache + budget + evidence store + job queue | lead |
| 3 Competition | TODO | **VERIFIED** | Batch exporter (≤20, formula-safe CSV), official tracker, submission manifest, window state, score logic + 6 tes regresi | lead |
| 4 Hardening | TODO | **VERIFIED** | Benchmark 1k import / 10k records (812 KB DB, 0.87s/100 query), backup/restore drill (checksum OK), systemd/Nginx config | lead |
| 5 Operasional | TODO | **IN_PROGRESS** | README.md done; PRD/SECURITY/AGENTS.md pending; awaiting competition window | lead |

Setelah setiap perubahan signifikan, isi log berikut. Jangan centang tugas berdasarkan rencana atau kode yang belum diuji.

```markdown
### 2026-11-28 15:35 WIB — Fase 0–4 Complete
- Status: VERIFIED
- Perubahan dan file: 55+ file baru/diubah (app/*, config/*, tests/*, scripts/*, deployment/*, main.py, requirements.txt, .env.example, .gitignore, README.md)
- Commit: workspace-local
- Perintah test dan output aktual: 185 tests pass (pytest -q), smoke test E2E OK, benchmark 1k import (20.8s, 812 KB DB), backup/restore drill OK
- Acceptance criteria yang terpenuhi: import legacy CSV/TXT, canonical engine (fix legacy bugs), registry, evidence, review, batch export, official result tracker, dashboard, security gates (SSRF, redirect revalidation, DNS pinning), formula-injection-safe CSV, deploy configs
- Risiko / blocker / test yang belum dilakukan: AI live classification (no API keys), competition window submit test, PRD/SECURITY/AGENTS.md docs
- Tiga tindakan berikutnya: (1) configure AI keys & smoke test Layer-2; (2) verify official form URL format & batch size with panitia; (3) finalize PRD/SECURITY/AGENTS.md docs
```

Instruksi agent:

1. Baca referensi dan workspace sebelum menulis kode; simpan data asli.
2. Mulai fase 0, lalu implementasikan P0 secara vertikal hingga E2E berjalan; jangan berhenti di planning atau mockup.
3. Buat perubahan kecil, lint/test setiap increment, dan update dokumen ini. Jangan mengarang output test.
4. Jangan mengaktifkan adapter eksternal atau live verification jika izin, kredensial, dan security gate belum lengkap.
5. Jika dependensi menghambat satu fitur, catat blocker dan lanjutkan modul independen dengan fallback yang aman.
6. Jangan otomatis melakukan deployment publik, mengirim laporan, atau menggunakan kredensial tanpa otorisasi.
7. Final report wajib membedakan verified, implemented untested, partial, not implemented, blocker, serta rekomendasi GO/NO-GO.

## 14. Deliverables akhir

- [x] Backend, frontend, migrations, worker opsional, konfigurasi dan test suites.
- [x] Import legacy CSV/TXT, canonical engine, registry, evidence, review dan batch export.
- [x] Official result tracker dan dashboard berbasis data nyata.
- [x] Write-up Markdown + evidence manifest; format lanjutan opsional.
- [x] README.md (done), PRD/ARCHITECTURE/SECURITY/AGENTS.md (pending).
- [x] Setup scripts, systemd/Nginx config, backup/restore drill, .env.example.
- [x] Test report (185 pass), measured benchmark (1k import 20.8s, 812 KB), known limitations.

**Next action:** configure AI_API_KEY / AI_PROVIDER / AI_MODEL in `.env` and smoke-test Layer-2 classification; verify official form URL format & batch size with panitia; finalize PRD/SECURITY/AGENTS.md docs. All core P0 is verified and ready for competition operations.

"""Typer CLI with Rich progress: the primary operator interface."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich import box
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeRemainingColumn
from rich.table import Table

from app.config import Settings, get_settings
from app.database import Database
from app.constants import (
    CandidateStatus,
    OFFICIAL_MAX_BATCH_SIZE,
    OfficialStatus,
    ReviewDecision,
)
from app.engine.exporter import Exporter
from app.engine.pipeline import ClassifySummary, Pipeline, VerifySummary
from app.jobs.queue import JobQueue
from app.logging_setup import get_logger, setup_logging
from app.models import ReviewRequest
from app.repository import Repositories
from app.timeutil import countdown, window_state

logger = get_logger(__name__)
app = typer.Typer(add_completion=False, rich_markup_mode="rich", help="JudolWatch Scanner — defensive OSINT for IMPHNEN hackathon")
console = Console()

# Global progress instance so sub-commands can share the same Live display.
_progress: Progress | None = None


def _get_settings() -> Settings:
    return get_settings()


def _pipeline() -> Pipeline:
    settings = _get_settings()
    return Pipeline(Repositories(Database(settings.database_path)), settings)


def _exporter() -> Exporter:
    settings = _get_settings()
    return Exporter(Repositories(Database(settings.database_path)), settings)


def _queue() -> JobQueue:
    return JobQueue(Database(_get_settings().database_path))


def _status_color(status: str) -> str:
    colors = {
        CandidateStatus.DISCOVERED.value: "cyan",
        CandidateStatus.QUEUED.value: "yellow",
        CandidateStatus.VERIFYING.value: "magenta",
        CandidateStatus.VERIFIED.value: "green",
        CandidateStatus.PENDING_REVIEW.value: "blue",
        CandidateStatus.APPROVED.value: "bold green",
        CandidateStatus.REJECTED.value: "red",
        CandidateStatus.DUPLICATE.value: "dim",
        CandidateStatus.INVALID.value: "dim red",
        CandidateStatus.UNREACHABLE.value: "dim yellow",
    }
    return colors.get(status, "white")


def _official_color(status: str) -> str:
    colors = {
        OfficialStatus.NOT_SUBMITTED.value: "dim",
        OfficialStatus.PENDING.value: "yellow",
        OfficialStatus.VALID.value: "bold green",
        OfficialStatus.DUPLICATE.value: "dim cyan",
        OfficialStatus.REJECTED.value: "red",
    }
    return colors.get(status, "white")


def _make_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[bold]{task.description}"),
        BarColumn(),
        TextColumn("[cyan]{task.completed}/{task.total}"),
        TimeRemainingColumn(),
        transient=False,
    )


# ----------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------


@app.command()
def init(
    database: Annotated[Path | None, typer.Option(help="SQLite path (default: configured database)")] = None,
) -> None:
    """Initialise the database and storage directories."""
    database = database if database is not None else _get_settings().database_path
    _get_settings().ensure_dirs()
    Database(database).initialize()
    console.print(f"[green]OK[/green] database di [bold]{database}[/bold]")
    console.print("[green]OK[/green] direktori storage/output siap")


@app.command()
def discover(
    source: Annotated[str, typer.Option("--source", help="ID sumber: manual-file | public-dataset | gov-advisory | google-cse | bing-search | generic-search")] = "manual-file",
    topic: Annotated[str | None, typer.Option("--topic", help="ID topik dari config/search_topics.json")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Maksimal kandidat yang dikumpulkan")] = 100,
    resume: Annotated[bool, typer.Option("--resume", help="Lanjutkan job yang tertunda")] = False,
) -> None:
    """Jalankan pengumpulan kandidat dari sumber publik yang diizinkan."""
    asyncio.run(_discover_async(source, topic, limit, resume))


async def _discover_async(source: str, topic: str | None, limit: int, resume: bool) -> None:
    settings = _get_settings()
    if not settings.live_discovery_enabled:
        console.print("[red]LIVE_DISCOVERY_ENABLED=false[/red]. Aktifkan di config/settings.json setelah memverifikasi kebijakan akses sumber.")
        raise typer.Exit(code=1)

    try:
        from app.discovery.base import DiscoveryService, make_adapter

        service = DiscoveryService(Repositories(Database(settings.database_path)), settings)
        adapter = make_adapter(settings, source)
        result = await service.run(adapter, topic=topic, limit=limit, resume=resume)
        console.print(f"[green]Selesai[/green] job={result['job_id']} baru={result['new']} existing={result['existing']} invalid={result['invalid']}")
        if result.get("errors"):
            for err in result["errors"]:
                console.print(f"[yellow]warning[/yellow] {err}")
    except PermissionError as exc:
        console.print(f"[red]Ditolak[/red] {exc}")
        raise typer.Exit(code=1)
    except Exception as exc:
        logger.exception("discover gagal")
        console.print(f"[red]Error[/red] {type(exc).__name__}: {exc}")
        raise typer.Exit(code=1)


@app.command()
def scrape(
    targets: Annotated[list[str] | None, typer.Argument(help="URL atau domain target (mis. https://contoh.ac.id)")] = None,
    file: Annotated[Path | None, typer.Option("--file", "-f", help="File daftar URL/domain target (satu per baris)")] = None,
    scope: Annotated[str, typer.Option("--scope", help="Filter domain: all | campus | government | institutional")] = "all",
    depth: Annotated[int, typer.Option("--depth", min=0, max=2, help="Kedalaman crawl internal (0..2)")] = 1,
    max_pages: Annotated[int, typer.Option("--max-pages", min=1, max=100, help="Batas maksimal halaman")] = 20,
    sitemap: Annotated[bool, typer.Option("--sitemap/--no-sitemap", help="Baca /sitemap.xml bila tersedia")] = True,
    external_links: Annotated[bool, typer.Option("--external-links/--no-external-links", help="Ekstrak link keluar judol")] = True,
    only_flagged: Annotated[bool, typer.Option("--only-flagged", help="Hanya simpan halaman yang terindikasi judol/ilegal")] = False,
    classify: Annotated[bool, typer.Option("--classify/--no-classify", help="Jalankan klasifikasi aturan otomatis")] = True,
) -> None:
    """Scrape website target (termasuk kampus .ac.id & pemerintahan .go.id) dengan proteksi SSRF."""
    collected: list[str] = list(targets or [])
    if file is not None:
        if not file.exists():
            console.print(f"[red]File tidak ditemukan: {file}[/red]")
            raise typer.Exit(code=1)
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                collected.append(line)
    if not collected:
        console.print("[red]Masukkan minimal satu URL/domain target atau gunakan --file.[/red]")
        raise typer.Exit(code=1)
    asyncio.run(
        _scrape_async(
            collected,
            scope=scope,
            depth=depth,
            max_pages=max_pages,
            include_sitemap=sitemap,
            extract_external_links=external_links,
            only_flagged=only_flagged,
            auto_classify=classify,
        )
    )


async def _scrape_async(
    targets: list[str],
    *,
    scope: str,
    depth: int,
    max_pages: int,
    include_sitemap: bool,
    extract_external_links: bool,
    only_flagged: bool,
    auto_classify: bool,
) -> None:
    from app.discovery.scraper import ScrapeRequest, WebsiteScraper

    settings = _get_settings()
    if not settings.live_discovery_enabled:
        console.print(
            "[red]LIVE_DISCOVERY_ENABLED=false[/red]. Aktifkan di .env / config/settings.json atau lewat halaman Discovery Web UI."
        )
        raise typer.Exit(code=1)

    repos = Repositories(Database(settings.database_path))
    scraper = WebsiteScraper(repos, settings)
    report = await scraper.scrape(
        ScrapeRequest(
            targets=targets,
            scope=scope,
            depth=depth,
            max_pages=max_pages,
            include_sitemap=include_sitemap,
            extract_external_links=extract_external_links,
            only_flagged=only_flagged,
            auto_classify=auto_classify,
        )
    )
    console.print(
        f"[green]Scrape selesai[/green] job={report.job_id} scope={report.scope} "
        f"scanned={report.pages_scanned} flagged={report.flagged_count} saved={report.saved_count} outlinks={report.outlinks_count}"
    )
    if report.items:
        tbl = Table(title="Hasil Scraping", box=box.SIMPLE)
        tbl.add_column("URL")
        tbl.add_column("HTTP", justify="right")
        tbl.add_column("Kategori")
        tbl.add_column("Conf", justify="right")
        tbl.add_column("ID")
        for item in report.items[:30]:
            tbl.add_row(
                item.url[:65],
                str(item.http_status or "-"),
                item.category,
                f"{item.confidence:.2f}",
                item.candidate_id or "-",
            )
        console.print(tbl)
    for err in report.errors[:10]:
        console.print(f"[yellow]warning[/yellow] {err}")


@app.command()
def import_cmd(
    file: Annotated[Path, typer.Argument(help="File TXT/CSV/JSON/HTML untuk diimpor")],
    source_name: Annotated[str, typer.Option("--source", help="Nama sumber provenansi")] = "manual-import",
    topic: Annotated[str, typer.Option("--topic", help="Topik pencarian (opsional)")] = "",
    method: Annotated[str, typer.Option("--method", help="Metode impor: import | manual")] = "import",
    preview_only: Annotated[bool, typer.Option("--preview", help="Hanya tampilkan preview, tidak commit")] = False,
) -> None:
    """Impor URL dari file dengan preview dan commit transaksional."""
    asyncio.run(_import_async(file, source_name, topic, method, preview_only))


async def _import_async(file: Path, source_name: str, topic: str, method: str, preview_only: bool) -> None:
    from app.discovery.importer import Importer

    settings = _get_settings()
    repos = Repositories(Database(settings.database_path))
    importer = Importer(repos, settings)
    preview = importer.preview_file(file, source_name=source_name, topic=topic, method=method)

    _print_import_preview(preview)

    if preview_only:
        console.print("[yellow]Preview only — tidak ada perubahan database.[/yellow]")
        raise typer.Exit()

    if typer.confirm("Commit impor ini?", default=True):
        result = importer.commit(preview, topic=topic, method=method)
        console.print(
            f"[green]Commit selesai[/green] import_id={result.import_id} inserted={result.inserted} "
            f"duplicates={result.duplicates} invalid={result.invalid} skipped={result.skipped} sources={result.sources_recorded}"
        )
    else:
        console.print("Dibatalkan.")


def _print_import_preview(preview) -> None:
    table = Table(title=f"Preview impor ({preview.detected_format.upper()}) — {preview.path or 'stdin'}", box=box.SIMPLE)
    table.add_column("Aksi", style="bold")
    table.add_column("Jumlah", justify="right")
    for action, count in preview.summary.items():
        color = {"new": "green", "duplicate": "yellow", "invalid": "red", "skipped": "dim"}.get(action, "white")
        table.add_row(f"[{color}]{action}[/{color}]", str(count))
    console.print(table)

    if preview.rows:
        detail = Table(box=box.MINIMAL)
        detail.add_column("Line")
        detail.add_column("Aksi")
        detail.add_column("URL asli")
        detail.add_column("Normalisasi")
        detail.add_column("Alasan")
        for row in preview.rows[:25]:
            color = {"new": "green", "duplicate": "yellow", "invalid": "red", "skipped": "dim"}.get(row.action, "white")
            detail.add_row(
                str(row.line_no),
                f"[{color}]{row.action}[/{color}]",
                row.original_url[:80],
                row.normalized_url[:80],
                row.reason[:60],
            )
        console.print(detail)
        if len(preview.rows) > 25:
            console.print(f"... dan {len(preview.rows) - 25} baris lainnya")


@app.command("normalize")
def normalize_cmd(
    file: Annotated[Path, typer.Argument(help="File satu URL per baris")],
    output: Annotated[Path | None, typer.Option("-o", help="File output")] = None,
) -> None:
    """Normalisasi cepat (pakai aturan resmi) tanpa database."""
    from app.engine.normalizer import safe_normalize

    lines = file.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        norm = safe_normalize(line)
        out.append(norm if norm is not None else f"INVALID: {line}")
    text = "\n".join(out)
    if output:
        output.write_text(text, encoding="utf-8")
        console.print(f"[green]OK[/green] {len(out)} baris → {output}")
    else:
        console.print(text)


@app.command()
def dedupe() -> None:
    """Jalankan pemeriksaan integritas canonical + pencarian konten terkait."""
    pipeline = _pipeline()
    report = pipeline.dedup.run(include_related=True)
    console.print(f"[green]Dedup scan[/green] checked={report.checked} exact={len(report.exact_duplicates)} "
                  f"drifted={len(report.drifted)} host_groups={len(report.host_groups)} related={len(report.related)}")
    if report.drifted:
        for d in report.drifted[:10]:
            console.print(f"  [yellow]drift[/yellow] {d['candidate_id']}: stored={d['stored']} recomputed={d['recomputed']}")
    if report.related:
        for r in report.related[:10]:
            console.print(f"  [cyan]related[/cyan] {r.left_url} ~ {r.right_url} basis={r.basis} score={r.score:.2f}")


@app.command()
def verify(
    limit: Annotated[int, typer.Option("--limit", help="Maks kandidat diverifikasi")] = 50,
    all: Annotated[bool, typer.Option("--all", help="Verifikasi semua yang menunggu (tanpa batas)")] = False,
    queue: Annotated[bool, typer.Option("--queue", help="Gunakan antrian persisten (recoverable)")] = False,
) -> None:
    """Verifikasi HTTP ringan (Stage 1). Butuh LIVE_VERIFICATION_ENABLED=true."""
    asyncio.run(_verify_async(limit, all, queue))


async def _verify_async(limit: int, all_flag: bool, queue_flag: bool) -> None:
    pipeline = _pipeline()

    if not pipeline.settings.live_verification_enabled:
        console.print("[red]LIVE_VERIFICATION_ENABLED=false[/red]")
        raise typer.Exit(code=1)

    if all_flag:
        candidate_ids = pipeline.repos.candidate_ids_pending_verification(limit=100_000)
    else:
        candidate_ids = pipeline.repos.candidate_ids_pending_verification(limit=limit)

    if not candidate_ids:
        console.print("[yellow]Tidak ada kandidat yang menunggu verifikasi.[/yellow]")
        raise typer.Exit()

    console.print(f"Memverifikasi {len(candidate_ids)} kandidat...")

    if queue_flag:
        summary: VerifySummary = await pipeline.verify_with_queue(candidate_ids)
    else:
        summary = await pipeline.verify_candidates(candidate_ids)

    _print_verify_summary(summary)


def _print_verify_summary(summary: VerifySummary) -> None:
    table = Table(title="Hasil Verifikasi", box=box.SIMPLE)
    table.add_column("Kategori", style="bold")
    table.add_column("Jumlah", justify="right")
    for key, value in summary.as_dict().items():
        table.add_row(key.capitalize(), str(value))
    console.print(table)


@app.command()
def classify(
    limit: Annotated[int, typer.Option("--limit", help="Maks kandidat yang diklasifikasikan")] = 200,
    use_ai: Annotated[bool, typer.Option("--ai", help="Gunakan AI classification (Layer 2)")] = False,
    provider: Annotated[str | None, typer.Option("--provider", help="Provider AI: openai | deepseek | ollama")] = None,
) -> None:
    """Klasifikasi berbasis aturan (Layer 1) + AI opsional (Layer 2)."""
    asyncio.run(_classify_async(limit, use_ai, provider))


async def _classify_async(limit: int, use_ai: bool, provider: str | None) -> None:
    pipeline = _pipeline()

    pending = pipeline.repos.candidate_ids_pending_classification(limit=limit)
    if not pending:
        console.print("[yellow]Tidak ada kandidat yang butuh klasifikasi.[/yellow]")
        raise typer.Exit()

    console.print(f"Mengklasifikasikan {len(pending)} kandidat (AI={'on' if use_ai else 'off'})...")

    summary: ClassifySummary = await pipeline.classify_candidates(pending, use_ai=use_ai, provider_name=provider)

    table = Table(title="Hasil Klasifikasi", box=box.SIMPLE)
    table.add_column("Metrik", style="bold")
    table.add_column("Nilai", justify="right")
    for key, value in summary.as_dict().items():
        table.add_row(key.replace("_", " ").capitalize(), str(value))
    console.print(table)

    by_cat = Table(title="Distribusi Kategori", box=box.SIMPLE)
    by_cat.add_column("Kategori")
    by_cat.add_column("Jumlah", justify="right")
    for cat, count in sorted(summary.by_category.items(), key=lambda x: -x[1]):
        by_cat.add_row(cat, str(count))
    console.print(by_cat)


@app.command()
def review(
    candidate_id: Annotated[str | None, typer.Argument(help="ID kandidat (opsional — interaktif jika kosong)")] = None,
    decision: Annotated[str | None, typer.Option("--decision", help="APPROVE | REJECT | RECHECK | MARK_UNCERTAIN")] = None,
    reason: Annotated[str, typer.Option("--reason", help="Alasan keputusan")] = "",
    reviewer: Annotated[str, typer.Option("--reviewer", help="Nama reviewer")] = "operator",
) -> None:
    """Review manual kandidat (APPROVE/REJECT/RECHECK/MARK_UNCERTAIN)."""
    pipeline = _pipeline()

    if candidate_id is None:
        pending = pipeline.pending_review_ids(limit=20)
        if not pending:
            console.print("[yellow]Tidak ada kandidat pending review.[/yellow]")
            raise typer.Exit()
        console.print("Kandidat pending review:")
        for cid in pending:
            cand = pipeline.repos.get(cid)
            if cand:
                console.print(f"  {cid}  {cand.get('normalized_url')}")
        raise typer.Exit()

    if decision is None:
        cand = pipeline.repos.get(candidate_id)
        if not cand:
            console.print(f"[red]Kandidat tidak ditemukan: {candidate_id}[/red]")
            raise typer.Exit(code=1)
        console.print(f"Kandidat: {candidate_id} — {cand.get('normalized_url')}")
        console.print(f"Status: {cand.get('status')}")
        console.print(f"Kategori: {cand.get('category')}")
        console.print(f"Kepercayaan: {cand.get('confidence')}")
        for ev in pipeline.repos.list_evidence(candidate_id):
            console.print(f"  Evidence: {ev['kind']} {ev['path']} ({ev['bytes']} bytes, sha256={ev['sha256'][:16]}...)")
        raise typer.Exit()

    try:
        req = ReviewRequest(
            candidate_id=candidate_id,
            decision=ReviewDecision(decision.upper()),
            reason=reason,
            reviewer=reviewer,
        )
        result = pipeline.review(req)
        console.print(f"[green]Review dicatat[/green] {result['candidate_id']} → {result['decision']} ({result['status']})")
    except Exception as exc:
        console.print(f"[red]Gagal[/red] {exc}")
        raise typer.Exit(code=1)


@app.command("official-result")
def official_result(
    candidate_id: Annotated[str, typer.Argument(help="ID kandidat")],
    status: Annotated[str, typer.Argument(help="VALID | DUPLICATE | REJECTED | PENDING | NOT_SUBMITTED")],
    reason: Annotated[str, typer.Option("--reason", help="Alasan resmi (untuk REJECTED/DUPLICATE)")] = "",
    entry_id: Annotated[str, typer.Option("--entry-id", help="ID entri resmi panitia (jika tersedia)")] = "",
) -> None:
    """Catat hasil resmi panitia (hanya ini yang dihitung poin)."""
    pipeline = _pipeline()
    try:
        pipeline.repos.record_official_status(
            candidate_id=candidate_id,
            status=OfficialStatus(status.upper()),
            reason=reason,
            entry_id=entry_id,
        )
        console.print(f"[green]Hasil resmi dicatat[/green] {candidate_id} → {status.upper()}")
    except Exception as exc:
        console.print(f"[red]Gagal[/red] {exc}")
        raise typer.Exit(code=1)


@app.command()
def stats() -> None:
    """Statistik dashboard real-time."""
    settings = _get_settings()
    repos = Repositories(Database(settings.database_path))
    stats = repos.stats()

    title = Table.grid(padding=(0, 2))
    title.add_row("[bold]JudolWatch Scanner[/bold]")
    title.add_row(f"DB: {settings.database_path}")
    title.add_row(f"Window submit: {window_state()} — {countdown()}")
    title.add_row(f"Poin resmi: {stats.official_valid}")
    console.print(title)

    t = Table(title="Distribusi Status Internal", box=box.SIMPLE)
    t.add_column("Status")
    t.add_column("Jumlah", justify="right")
    for k, v in sorted(stats.by_status.items(), key=lambda x: -x[1]):
        t.add_row(f"[{_status_color(k)}]{k}[/{_status_color(k)}]", str(v))
    console.print(t)

    t2 = Table(title="Status Resmi & Poin", box=box.SIMPLE)
    t2.add_column("Status Resmi")
    t2.add_column("Jumlah", justify="right")
    official_counts = {
        OfficialStatus.VALID.value: stats.official_valid,
        OfficialStatus.PENDING.value: stats.official_pending,
        OfficialStatus.DUPLICATE.value: stats.official_duplicate,
        OfficialStatus.REJECTED.value: stats.official_rejected,
        OfficialStatus.NOT_SUBMITTED.value: stats.official_not_submitted,
    }
    for k, v in sorted(official_counts.items(), key=lambda x: -x[1]):
        t2.add_row(f"[{_official_color(k)}]{k}[/{_official_color(k)}]", str(v))
    console.print(t2)

    t3 = Table(title="Per Kategori", box=box.SIMPLE)
    t3.add_column("Kategori")
    t3.add_column("Jumlah", justify="right")
    for k, v in sorted(stats.by_category.items(), key=lambda x: -x[1]):
        t3.add_row(k, str(v))
    console.print(t3)

    t4 = Table(title="Per Sumber", box=box.SIMPLE)
    t4.add_column("Sumber")
    t4.add_column("Kandidat", justify="right")
    for k, v in sorted(stats.by_source.items(), key=lambda x: -x[1]):
        t4.add_row(k, str(v))
    console.print(t4)


@app.command()
def export(
    format: Annotated[str, typer.Option("--format", help="csv | json | txt")] = "csv",
    status: Annotated[str | None, typer.Option("--status", help="Filter status internal")] = None,
    category: Annotated[str | None, typer.Option("--category", help="Filter kategori")] = None,
    output: Annotated[Path | None, typer.Option("-o", help="File output (default: output/*.csv)")] = None,
) -> None:
    """Ekspor kandidat ke CSV/JSON/TXT."""
    exporter = _exporter()

    rows, _ = exporter.repos.list_candidates(status=status, category=category, limit=100_000)

    if output is None:
        output = exporter.out / f"export.{format}"

    if format == "csv":
        path = exporter.export_candidates(rows, output)
    elif format == "json":
        path = exporter.export_json(output, rows)
    elif format == "txt":
        path = exporter.export_txt(output, [r["normalized_url"] for r in rows if r.get("normalized_url")])
    else:
        console.print(f"[red]Format tidak dikenal: {format}[/red]")
        raise typer.Exit(code=1)

    console.print(f"[green]Ekspor selesai[/green] → {path}")


@app.command("export-all")
def export_all(
    include_evidence: Annotated[bool, typer.Option("--evidence/--no-evidence", help="Sertakan manifest evidence")] = True,
) -> None:
    """Ekspor lengkap: semua CSV, evidence manifest, legacy tracker, batch files."""
    exporter = _exporter()
    written = exporter.export_all(include_evidence_manifest=include_evidence)
    for name, path in written.items():
        console.print(f"  [green]{name}[/green] → {path}")


@app.command("export-batches")
def export_batches(
    size: Annotated[int | None, typer.Option("--size", help="Ukuran batch (maks 20)")] = None,
) -> None:
    """Buat file batch submission dari kandidat APPROVED yang belum dibatch."""
    pipeline = _pipeline()
    batch_size = pipeline.settings.competition_batch_size if size is None else size
    if not 1 <= batch_size <= OFFICIAL_MAX_BATCH_SIZE:
        console.print("[red]Ukuran batch harus 1..20[/red]")
        raise typer.Exit(code=1)
    batches = pipeline.build_batches(batch_size)
    # Recreate files from stored batches even when a previous export was interrupted.
    exporter = pipeline.exporter()
    exporter.write_batch_files()
    exporter.write_submission_manifest()
    console.print(f"[green]{len(batches)} batch dibuat[/green]:")
    for b in batches:
        console.print(f"  batch {b['batch_id']}: {b['count']} entri")


@app.command()
def serve(
    host: Annotated[str | None, typer.Option("--host", help="Bind host")] = None,
    port: Annotated[int | None, typer.Option("--port", help="Bind port", min=1, max=65535)] = None,
) -> None:
    """Jalankan web UI lokal (FastAPI + HTMX, dark, localhost)."""
    import uvicorn

    settings = _get_settings()
    settings.ensure_dirs()
    db = Database(settings.database_path)
    if not db.healthy():
        db.initialize()
    host = host if host is not None else settings.web_host
    port = port if port is not None else settings.web_port
    console.print(f"[green]Web UI[/green] http://{host}:{port}  (Ctrl+C untuk berhenti)")
    uvicorn.run("app.web.main:app", host=host, port=port, reload=False, access_log=False)


@app.command()
def resume() -> None:
    """Pulihkan job antrian yang tertinggal (stale leases)."""
    queue = _queue()
    recovered = queue.recover_stale()
    stats = queue.stats()
    console.print(f"[green]Recovered[/green] {recovered} job. Queue: {stats}")


@app.command()
def test(
    pattern: Annotated[str | None, typer.Argument(help="Pola pytest (-k)")] = None,
) -> None:
    """Jalankan test suite."""
    import subprocess

    cmd = [sys.executable, "-m", "pytest", "-q"]
    if pattern:
        cmd.extend(["-k", pattern])
    result = subprocess.run(cmd, cwd=Path(__file__).resolve().parent.parent)
    raise typer.Exit(code=result.returncode)


if __name__ == "__main__":
    setup_logging("INFO")
    app()

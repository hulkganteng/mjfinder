"""FastAPI web UI — minimal, dark, localhost-only."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..config import CONFIG_DIR, get_settings, load_topics, reload_settings
from ..constants import CandidateStatus, POLICY_VERSION
from ..database import Database
from ..discovery.scraper import ScrapeRequest, WebsiteScraper
from ..engine.extractor import extract_any
from ..engine.validator import validate_url
from ..repository import Repositories
from ..timeutil import window_state


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    settings = get_settings()
    settings.ensure_dirs()
    db = Database(settings.database_path)
    if not db.healthy():
        db.initialize()
    yield


app = FastAPI(title="JudolWatch Scanner", docs_url="/docs", redoc_url=None, lifespan=_lifespan)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=BASE_DIR / "templates")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


def _repos() -> Repositories:
    return Repositories(Database(get_settings().database_path))


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    repos = _repos()
    stats = repos.stats()
    return TEMPLATES.TemplateResponse(request, "dashboard.html", {"stats": stats})


def _discovery_context(
    *,
    notice: str = "",
    scrape_report=None,
    import_report: dict[str, int] | None = None,
    targets_input: str = "",
    scope: str = "all",
    depth: int = 1,
    max_pages: int = 20,
) -> dict:
    settings = get_settings()
    repos = _repos()
    jobs = repos.db.q("SELECT * FROM discovery_jobs ORDER BY created_at DESC LIMIT 20")
    topics = load_topics().get("topics", [])
    return {
        "jobs": jobs,
        "live_enabled": settings.live_discovery_enabled,
        "topics": topics,
        "notice": notice,
        "scrape_report": scrape_report,
        "import_report": import_report,
        "targets_input": targets_input,
        "scope": scope,
        "depth": depth,
        "max_pages": max_pages,
    }


@app.get("/discovery", response_class=HTMLResponse)
async def discovery(request: Request):
    return TEMPLATES.TemplateResponse(request, "discovery.html", _discovery_context())


@app.post("/discovery/toggle-live")
async def discovery_toggle_live():
    settings = get_settings()
    new_value = not settings.live_discovery_enabled
    settings_file = CONFIG_DIR / "settings.json"
    payload: dict = {}
    if settings_file.exists():
        try:
            raw = json.loads(settings_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                payload = raw
        except (OSError, json.JSONDecodeError):
            payload = {}
    payload["live_discovery_enabled"] = new_value
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.environ["LIVE_DISCOVERY_ENABLED"] = "true" if new_value else "false"
    reload_settings()
    return RedirectResponse(url="/discovery", status_code=303)


@app.post("/discovery/scrape", response_class=HTMLResponse)
async def discovery_scrape(
    request: Request,
    targets: str = Form(""),
    scope: str = Form("all"),
    depth: int = Form(1),
    max_pages: int = Form(20),
    include_sitemap: bool = Form(False),
    extract_external_links: bool = Form(False),
    auto_classify: bool = Form(False),
    only_flagged: bool = Form(False),
):
    target_list = [line.strip() for line in targets.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not target_list:
        return TEMPLATES.TemplateResponse(
            request,
            "discovery.html",
            _discovery_context(
                notice="Masukkan minimal satu URL atau domain target.",
                targets_input=targets,
                scope=scope,
                depth=depth,
                max_pages=max_pages,
            ),
            status_code=400,
        )

    settings = get_settings()
    repos = _repos()
    scraper = WebsiteScraper(repos, settings)
    try:
        report = await scraper.scrape(
            ScrapeRequest(
                targets=target_list,
                scope=scope,
                depth=depth,
                max_pages=max_pages,
                include_sitemap=include_sitemap,
                extract_external_links=extract_external_links,
                only_flagged=only_flagged,
                auto_classify=auto_classify,
            )
        )
        return TEMPLATES.TemplateResponse(
            request,
            "discovery.html",
            _discovery_context(
                scrape_report=report,
                targets_input=targets,
                scope=scope,
                depth=depth,
                max_pages=max_pages,
            ),
        )
    except PermissionError as exc:
        return TEMPLATES.TemplateResponse(
            request,
            "discovery.html",
            _discovery_context(
                notice=str(exc),
                targets_input=targets,
                scope=scope,
                depth=depth,
                max_pages=max_pages,
            ),
            status_code=403,
        )


@app.post("/discovery/import-urls", response_class=HTMLResponse)
async def discovery_import_urls(
    request: Request,
    urls_text: str = Form(""),
    source_name: str = Form("manual-input"),
    topic: str = Form(""),
):
    repos = _repos()
    report = extract_any(
        urls_text,
        source_name=(source_name or "manual-input").strip()[:64],
        source_ref="web-ui",
        topic=(topic or "").strip()[:64],
    )
    inserted = 0
    duplicates = 0
    invalid = 0
    for item in report.urls:
        validation = validate_url(item.original_url)
        if not validation.ok or validation.canonical is None:
            invalid += 1
            continue
        _cid, created = repos.ensure_candidate(
            item.original_url,
            validation.canonical,
            status=CandidateStatus.DISCOVERED,
            source_name=item.source_name,
            source_ref=item.source_ref,
            method="manual-web",
            topic=item.topic,
            raw_text=item.raw_text,
            policy_version=POLICY_VERSION,
        )
        if created:
            inserted += 1
        else:
            duplicates += 1

    return TEMPLATES.TemplateResponse(
        request,
        "discovery.html",
        _discovery_context(import_report={"inserted": inserted, "duplicates": duplicates, "invalid": invalid}),
    )


@app.get("/candidates", response_class=HTMLResponse)
async def candidates(
    request: Request,
    status: str | None = None,
    category: str | None = None,
    search: str | None = None,
    page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=200)] = 50,
):
    repos = _repos()
    offset = (page - 1) * per_page
    rows, total = repos.list_candidates(status=status, category=category, query=search, limit=per_page, offset=offset)
    pages = max(1, (total + per_page - 1) // per_page)
    return TEMPLATES.TemplateResponse(
        request,
        "candidates.html",
        {
            "candidates": rows,
            "page": page,
            "pages": pages,
            "total": total,
            "per_page": per_page,
            "status": status or "",
            "category": category or "",
            "search": search or "",
        },
    )


@app.get("/candidates/{candidate_id}", response_class=HTMLResponse)
async def candidate_detail(request: Request, candidate_id: str):
    repos = _repos()
    candidate = repos.get(candidate_id)
    if not candidate:
        return HTMLResponse("Not found", status_code=404)
    sources = repos.list_sources(candidate_id)
    verifications = repos.verification_history(candidate_id)
    classifications = repos.classification_history(candidate_id)
    evidence = repos.list_evidence(candidate_id)
    reviews = repos.list_reviews(candidate_id)
    submissions = repos.submission_records(candidate_id)
    return TEMPLATES.TemplateResponse(
        request,
        "candidate_detail.html",
        {
            "c": candidate,
            "sources": sources,
            "verifications": verifications,
            "classifications": classifications,
            "evidence": evidence,
            "reviews": reviews,
            "submissions": submissions,
        },
    )


@app.get("/review", response_class=HTMLResponse)
async def review_list(request: Request):
    rows, _ = _repos().list_candidates(status=CandidateStatus.PENDING_REVIEW.value, limit=200)
    return TEMPLATES.TemplateResponse(request, "review.html", {"candidates": rows})


@app.get("/export", response_class=HTMLResponse)
async def export_page(request: Request):
    settings = get_settings()
    repos = _repos()
    batches = repos.list_batches()
    return TEMPLATES.TemplateResponse(
        request,
        "export.html",
        {"batches": batches, "batch_size": settings.competition_batch_size},
    )


@app.get("/health")
async def health():
    settings = get_settings()
    repos = _repos()
    db_ok = repos.db.healthy()
    return JSONResponse(
        {"ok": db_ok, "database": str(settings.database_path), "window_state": window_state()},
        status_code=200 if db_ok else 503,
    )


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    settings = get_settings()
    public = settings.to_public_dict()
    return TEMPLATES.TemplateResponse(
        request, "settings.html", {"settings": public, "problems": settings.validate_safety()}
    )

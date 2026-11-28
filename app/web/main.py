"""FastAPI web UI — minimal, dark, localhost-only."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..config import get_settings, reload_settings
from ..repository import Repositories

app = FastAPI(title="JudolWatch Scanner", docs_url="/docs", redoc_url=None)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=BASE_DIR / "templates")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


def _repos():
    return Repositories(get_settings().database)


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    settings = get_settings()
    repos = _repos()
    stats = repos.stats()
    return TEMPLATES.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "stats": stats,
            "window_state": "OPEN",  # computed client-side or passed from server
            "countdown": "—",
            "submit_open": False,
        },
    )


@app.get("/discovery", response_class=HTMLResponse)
async def discovery(request: Request):
    settings = get_settings()
    repos = _repos()
    jobs = repos.db.q("SELECT * FROM discovery_jobs ORDER BY created_at DESC LIMIT 20")
    return TEMPLATES.TemplateResponse("discovery.html", {"request": request, "jobs": jobs, "live_enabled": settings.live_discovery_enabled})


@app.get("/candidates", response_class=HTMLResponse)
async def candidates(
    request: Request,
    status: str | None = None,
    category: str | None = None,
    search: str | None = None,
    page: int = 1,
    per_page: int = 50,
):
    repos = _repos()
    offset = (page - 1) * per_page
    rows, total = repos.list_candidates(status=status, category=category, query=search, limit=per_page, offset=offset)
    pages = max(1, (total + per_page - 1) // per_page)
    return TEMPLATES.TemplateResponse(
        "candidates.html",
        {
            "request": request,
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
        "candidate_detail.html",
        {
            "request": request,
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
async def review_list(request: Request, status: str | None = None):
    repos = _repos()
    pending = repos.pending_review_ids(limit=200)
    rows = []
    for cid in pending:
        c = repos.get(cid)
        if c:
            rows.append(c)
    return TEMPLATES.TemplateResponse("review.html", {"request": request, "candidates": rows})


@app.get("/export", response_class=HTMLResponse)
async def export_page(request: Request):
    settings = get_settings()
    repos = _repos()
    batches = repos.list_batches()
    return TEMPLATES.TemplateResponse(
        "export.html",
        {"request": request, "batches": batches, "batch_size": settings.competition_batch_size},
    )


@app.get("/health")
async def health():
    settings = get_settings()
    repos = _repos()
    db_ok = repos.healthy()
    return {
        "ok": db_ok,
        "database": str(settings.database_path),
        "window_state": "OPEN",
    }


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    settings = get_settings()
    public = settings.to_public_dict()
    return TEMPLATES.TemplateResponse("settings.html", {"request": request, "settings": public, "problems": settings.validate_safety()})
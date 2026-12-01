import logging
import os
import traceback
from time import perf_counter
from pathlib import Path

from Api.config import settings
from fastapi import FastAPI
from fastapi.exceptions import HTTPException as FastAPIHTTPException
from fastapi.requests import Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.concurrency import run_in_threadpool

from Api.database import ensure_core_schema, get_connection, get_connection_pool_stats
from Api import educational_project_organizations
from Api.educational_project_organization_routes import router as educational_project_router
from Api.routes import router as users_router
from Api.integration_assessment_configuration_routes import router as integration_configurations_router
from Api.telegram_channel_routes import router as telegram_channel_router
from Api.assessment_preparation_queue import assessment_preparation_queue
from Api.product_cycle_preparation_queue import product_cycle_preparation_queue
from Api.assessment_analysis_queue import assessment_analysis_queue
from Api.system_logging import configure_application_logging, configure_database_logging, write_system_log
from Api.web_session_service import web_session_service
from Api.m5_generation_lab import ensure_lab_schema

app = FastAPI(title="Agent_4K API", docs_url=None)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.include_router(users_router)
app.include_router(integration_configurations_router)
app.include_router(telegram_channel_router)
app.include_router(educational_project_router)
logger = logging.getLogger("agent4k")

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
DEV_PREVIEWS_DIR = BASE_DIR / "dev_previews"
SWAGGER_UI_DIR = WEB_DIR / "vendor" / "swagger-ui"

if os.getenv("AGENT4K_ISOLATED_STAND") == "1":
    from Api.schema_bootstrap import check_schema
    with get_connection() as connection:
        check_schema(connection)
ensure_core_schema()
if educational_project_organizations.registration_enabled(settings):
    with get_connection() as educational_project_connection:
        educational_project_connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            ("educational-project-organization-schema",),
        )
        educational_project_organizations.ensure_schema(educational_project_connection)
        educational_project_connection.commit()
if settings.tg_student_channel_enabled:
    from Api.telegram_channel import ensure_schema as ensure_telegram_schema
    with get_connection() as telegram_schema_connection:
        ensure_telegram_schema(telegram_schema_connection)
        telegram_schema_connection.commit()

with get_connection() as connection:
    if settings.deletion_ledger_path:
        from Api.deletion_ledger import assert_reconciled
        assert_reconciled(connection, settings.deletion_ledger_path)
    ensure_lab_schema(connection)
    connection.commit()
web_session_service.ensure_schema()
configure_application_logging()
if settings.runtime_logs_to_db:
    configure_database_logging()
logger.info("Agent_4K API startup complete")

app.mount("/favicons", StaticFiles(directory=WEB_DIR / "favicons"), name="favicons")
app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")
app.mount("/swagger-ui", StaticFiles(directory=SWAGGER_UI_DIR), name="swagger-ui")
if os.getenv("AGENT4K_ENABLE_SCREEN_PREVIEWS") == "1":
    app.mount("/__screen-previews", StaticFiles(directory=DEV_PREVIEWS_DIR), name="screen-previews")


@app.on_event("startup")
def start_background_workers() -> None:
    assessment_preparation_queue.start()
    product_cycle_preparation_queue.start()
    assessment_analysis_queue.start()
    from Api import m6_worker_v2 as m6_worker
    from Api.m10_test_gateway import enabled as browser_test_gateway_enabled
    if not browser_test_gateway_enabled():
        m6_worker.start()
    from Api import m7_completion_worker
    m7_completion_worker.start()
    from Api import m10_orchestration
    m10_orchestration.start()


@app.on_event("shutdown")
def stop_background_workers() -> None:
    assessment_preparation_queue.stop()
    product_cycle_preparation_queue.stop()
    assessment_analysis_queue.stop()
    from Api import m6_worker_v2 as m6_worker
    m6_worker.stop()
    from Api import m7_completion_worker
    m7_completion_worker.stop()
    from Api import m10_orchestration
    m10_orchestration.stop()


def _resolve_request_user(request: Request):
    if getattr(request.state, "_log_user_resolved", False):
        return getattr(request.state, "_log_user", None)
    token = request.cookies.get("agent4k_session_token")
    current_user = web_session_service.get_user_by_token(token) if token else None
    request.state._log_user = current_user
    request.state._log_user_resolved = True
    return current_user


def _is_static_request_path(path: str) -> bool:
    return (
        path == "/"
        or path.startswith("/web/")
        or path.startswith("/favicons/")
        or path.startswith("/__screen")
    )


def _should_persist_request_audit(request: Request, status_code: int) -> bool:
    path = str(request.url.path)
    if _is_static_request_path(path):
        return False
    if status_code >= 500:
        return True
    if request.method.upper() != "GET":
        return True
    return False


@app.middleware("http")
async def disable_browser_cache(request: Request, call_next):
    started_at = perf_counter()
    current_user = None if _is_static_request_path(str(request.url.path)) else await run_in_threadpool(_resolve_request_user, request)
    client_ip = request.client.host if request.client else None
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/web/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    if settings.audit_logs_to_db and _should_persist_request_audit(request, response.status_code):
        await run_in_threadpool(write_system_log,
            level="INFO",
            logger_name="http.audit",
            message=f"{request.method} {request.url.path} -> {response.status_code}",
            event_type="http_request",
            source="fastapi",
            request_method=request.method,
            request_path=str(request.url.path),
            status_code=response.status_code,
            user_id=current_user.id if current_user else None,
            client_ip=client_ip,
            payload={
                "duration_ms": round((perf_counter() - started_at) * 1000, 2),
                "query_params": dict(request.query_params),
            },
        )
    return response


@app.middleware("http")
async def log_unhandled_exceptions(request: Request, call_next):
    started_at = perf_counter()
    current_user = None
    client_ip = request.client.host if request.client else None
    try:
        if not _is_static_request_path(str(request.url.path)):
            current_user = await run_in_threadpool(_resolve_request_user, request)
        return await call_next(request)
    except FastAPIHTTPException:
        raise
    except Exception as exc:
        traceback_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        if settings.audit_logs_to_db and not _is_static_request_path(str(request.url.path)):
            await run_in_threadpool(write_system_log,
                level="ERROR",
                logger_name="http.exception",
                message=f"Unhandled exception during {request.method} {request.url.path}: {exc}",
                event_type="http_exception",
                source="fastapi",
                request_method=request.method,
                request_path=str(request.url.path),
                status_code=500,
                user_id=current_user.id if current_user else None,
                client_ip=client_ip,
                payload={
                    "duration_ms": round((perf_counter() - started_at) * 1000, 2),
                    "query_params": dict(request.query_params),
                },
                traceback_text=traceback_text,
            )
        logger.exception("Unhandled exception for %s %s", request.method, request.url.path)
        raise


@app.get("/health/ready", include_in_schema=False)
def readiness() -> dict:
    with get_connection() as connection:
        connection.execute("SELECT 1").fetchone()
        if os.getenv("AGENT4K_ISOLATED_STAND") == "1":
            from Api.schema_bootstrap import check_schema
            from Api.m8_recommendations import load_package
            from Api.m8_report_package import load_package as load_report_package
            check_schema(connection)
            load_package(); load_report_package()
    return {
        "status": "ready",
        "database": "ready",
        "database_pool": get_connection_pool_stats(),
        "llm_enabled": bool(settings.deepseek_api_keys),
        "gateway_mode": "synthetic" if os.getenv("AGENT4K_BROWSER_TEST_GATEWAY") == "1" else "provider",
        "llm_max_concurrency_per_worker": settings.deepseek_max_concurrency,
        "assessment_queue": assessment_preparation_queue.stats(),
        "analysis_queue": assessment_analysis_queue.stats(),
    }


@app.get("/app-config.js", include_in_schema=False)
def app_config() -> Response:
    external_transfer_enabled = (
        "true" if settings.assessment_external_answer_transfer_enabled else "false"
    )
    return Response(
        content=(
            "window.__APP_CONFIG__ = Object.freeze({"
            f"assessmentExternalAnswerTransferEnabled: {external_transfer_enabled}"
            "});"
        ),
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/docs", include_in_schema=False)
def custom_swagger_ui_html() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - Swagger UI",
        swagger_js_url="/swagger-ui/swagger-ui-bundle.js",
        swagger_css_url="/swagger-ui/swagger-ui.css",
    )


@app.get("/")
def read_root() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/__screens")
def read_screen_gallery() -> FileResponse:
    if os.getenv("AGENT4K_ENABLE_SCREEN_PREVIEWS") != "1":
        raise FastAPIHTTPException(status_code=404, detail="Screen previews are disabled.")
    return FileResponse(DEV_PREVIEWS_DIR / "screen-gallery.html")


@app.get("/__screen-canvas")
def read_screen_canvas() -> HTMLResponse:
    if os.getenv("AGENT4K_ENABLE_SCREEN_PREVIEWS") != "1":
        raise FastAPIHTTPException(status_code=404, detail="Screen previews are disabled.")
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace(
        '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js" defer></script>',
        '<script src="/__screen-previews/preview-app-stub.js"></script>\n'
        '  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js" defer></script>',
    )
    return HTMLResponse(html)

import asyncio
import traceback
from contextlib import asynccontextmanager
from typing     import AsyncGenerator
from uuid       import uuid4

from fastapi                 import FastAPI, Request, status
from fastapi.exceptions      import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses       import JSONResponse
from sqlalchemy              import text
from starlette.exceptions    import HTTPException as StarletteHTTPException

from app.api.v1.router              import router as v1_router
from app.core.config                import settings
from app.core.db                    import engine, getStaticSession
from app.core.httpx_client          import create_httpx_client, set_global_httpx_client
from app.core.log                   import logger
from app.middleware                 import AuthMiddleware, LogMiddleware, TraceMiddleware
from app.services.dispensing_service import DispensingService

process_id = uuid4()


def _ensure_stock_scope_columns() -> None:
    """Idempotently ensure stock_scope columns exist on stock_batch and stock_movement."""
    stmts = (
        "ALTER TABLE data.stock_batch ADD COLUMN IF NOT EXISTS stock_scope VARCHAR(20) NOT NULL DEFAULT 'DAILY'",
        "CREATE INDEX IF NOT EXISTS ix_data_stock_batch_scope ON data.stock_batch (stock_scope)",
        "ALTER TABLE data.stock_movement ADD COLUMN IF NOT EXISTS stock_scope VARCHAR(20) NOT NULL DEFAULT 'DAILY'",
        "CREATE INDEX IF NOT EXISTS ix_data_stock_movement_scope ON data.stock_movement (stock_scope)",
    )
    try:
        with engine.begin() as conn:
            for sql in stmts:
                conn.execute(text(sql))
    except Exception:
        logger.error(f"Startup stock_scope schema check error\n{traceback.format_exc()}")


def _run_auto_assign_once() -> None:
    session = getStaticSession()
    try:
        res = DispensingService.auto_assign_daily_usage(session, username = "SYSTEM", force = False)
        if res.get("created_count", 0) > 0:
            logger.info(
                "Background auto-assign completed"
                , f"created_count: {res['created_count']}"
                , f"patient_count: {res['patient_count']}"
                , f"days: {res.get('assigned_days')}"
            )
    except Exception:
        logger.error(f"Background auto-assign error\n{traceback.format_exc()}")
    finally:
        session.close()


async def _auto_assign_scheduler() -> None:
    while True:
        await asyncio.to_thread(_run_auto_assign_once)
        await asyncio.sleep(900)  # check every 15 minutes


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info(f"Process started... {process_id}")

    if "*" in settings.WHITE_LIST_CORS:
        logger.warn(
            "WHITE_LIST_CORS contains '*' with allow_credentials=True — "
            "browsers reject HttpOnly cookies with wildcard CORS origins."
        )

    _ensure_stock_scope_columns()

    httpx_client           = create_httpx_client()
    app.state.httpx_client = httpx_client
    set_global_httpx_client(httpx_client)
    auto_assign_task       = asyncio.create_task(_auto_assign_scheduler())

    try:
        yield
    finally:
        auto_assign_task.cancel()
        try:
            await auto_assign_task
        except asyncio.CancelledError:
            pass
        set_global_httpx_client(None)
        app.state.httpx_client = None
        try:
            await httpx_client.aclose()
        except Exception:
            logger.error(f"Error closing httpx client\n{traceback.format_exc()}")

        try:
            engine.dispose()
        except Exception:
            logger.error(f"Error disposing DB engine\n{traceback.format_exc()}")

        logger.info(f"Process stopped... {process_id}")


is_prod = settings.ENVIRONMENT.lower() == "prod"

app = FastAPI(
    title         = settings.PROJECT_NAME
    , openapi_url = None if is_prod else f"{settings.API_V1_STR}/openapi.json"
    , docs_url    = None if is_prod else "/docs"
    , redoc_url   = None if is_prod else "/redoc"
    , lifespan    = lifespan
)

# Request flow:  TraceMiddleware → CORSMiddleware → AuthMiddleware → LogMiddleware (Pure ASGI) → Route
# Response flow: Route → LogMiddleware → AuthMiddleware → CORSMiddleware → TraceMiddleware
app.add_middleware(LogMiddleware)
app.add_middleware(AuthMiddleware)
app.add_middleware(
    CORSMiddleware
    , allow_origins     = settings.WHITE_LIST_CORS
    , allow_credentials = True
    , allow_methods     = ["*"]
    , allow_headers     = ["*"]
)
app.add_middleware(TraceMiddleware)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exception: StarletteHTTPException):
    return await LogMiddleware.http_exception(request=request, exception=exception)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exception: RequestValidationError):
    return await LogMiddleware.validation_exception(request=request, exception=exception)


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exception: Exception):
    """Catch all unhandled exceptions and log with full traceback."""
    from app.services.telegram_messenger import TelegramMessenger
    client_ip = (
        request.headers.get("x-real-ip")
        or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )
    TelegramMessenger.notify(
        event_key = "SYSTEM_ERRORS"
        , title   = f"Unhandled 500: {type(exception).__name__}"
        , level   = "CRITICAL"
        , actor   = "SYSTEM"
        , fields  = {
            "Method"  : request.method
            , "Path"  : request.url.path
            , "Error" : f"{type(exception).__name__}: {str(exception)[:240]}"
            , "Client": client_ip
        }
    )
    return await LogMiddleware.unhandled_exception(request=request, exception=exception)


app.include_router(v1_router, prefix = settings.API_V1_STR)


@app.get("/health", tags = ["Health"])
def health():
    return {
        "status"    : "ok"
        , "service" : settings.PROJECT_NAME
    }


@app.get("/health/ready", tags = ["Health"])
def health_ready():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {
            "status"     : "ready"
            , "database" : "ok"
            , "service"  : settings.PROJECT_NAME
        }
    except Exception as db_error:
        logger.error(f"Health readiness check failed: {str(db_error)}")
        return JSONResponse(
            status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            , content   = {
                "status"     : "unavailable"
                , "database" : "error"
                , "service"  : settings.PROJECT_NAME
            }
        )

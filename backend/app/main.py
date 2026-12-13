from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pymongo import AsyncMongoClient
from pymongo.errors import (
    ConfigurationError,
    InvalidURI,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
)

from .access import configure_access
from .branch_rules import router as branch_rules_router
from .catalogue import router as catalogue_router
from .controllers.aftersales import router as aftersales_router
from .controllers.appointments import router as appointments_router
from .controllers.commercial import router as commercial_router
from .controllers.customer_records import router as customer_records_router
from .controllers.funding import router as funding_router
from .controllers.health import router as health_router
from .controllers.overview import router as overview_router
from .controllers.reports import router as reports_router
from .controllers.retention import router as retention_router
from .controllers.sales import router as sales_router
from .engagement import router as engagement_router
from .errors import ApplicationError
from .evidence import router as evidence_router
from .fleet import router as fleet_router
from .fulfillment import router as fulfillment_router
from .integrations import router as integrations_router
from .inventory import router as inventory_router
from .jobs import router as jobs_router
from .operations import log_api_request
from .operations import router as operations_router
from .privacy import router as privacy_router
from .schema_setup import initialize_database, require_database_schema
from .services.operational_alerts import CONFLICTS
from .settings import database_settings, deployment_mode, setting
from .sharing import router as sharing_router
from .worklists import router as worklists_router
from .workspace import ZONE as ZONE


def create_app(uri=None, database=None):
    mode = deployment_mode()

    @asynccontextmanager
    async def lifespan(app):
        mongo_uri, database_name = database_settings(uri, database)
        try:
            client = AsyncMongoClient(mongo_uri, tz_aware=True, serverSelectionTimeoutMS=10000)
        except (ConfigurationError, InvalidURI):
            raise RuntimeError("MongoDB configuration is invalid. Check the connection URI and SRV DNS settings.") from None
        async with client:
            db = client[database_name] if database_name else client.get_default_database(default="fieldwork_auto")
            try:
                await client.admin.command("ping")
                if mode == "production":
                    topology = await client.admin.command("hello")
                    if not (topology.get("setName") or topology.get("msg") == "isdbgrid"):
                        raise RuntimeError("Production MongoDB must support transactions through a replica set or cluster.")
            except ServerSelectionTimeoutError:
                raise RuntimeError("MongoDB is unreachable. Check cluster availability and Atlas Network Access.") from None
            except OperationFailure:
                raise RuntimeError("MongoDB rejected the connection. Check the database credentials and privileges.") from None
            if mode == "production":
                await require_database_schema(db)
            else:
                await initialize_database(db)
            app.state.db = db
            yield

    app = FastAPI(title="Fieldwork Automotive CRM", version="0.1.0", lifespan=lifespan,
                  docs_url=None if mode == "production" else "/docs",
                  redoc_url=None if mode == "production" else "/redoc",
                  openapi_url=None if mode == "production" else "/openapi.json")

    app.include_router(health_router)
    app.include_router(overview_router)
    app.include_router(sales_router)
    app.include_router(customer_records_router)
    app.include_router(appointments_router)
    app.include_router(inventory_router)
    app.include_router(catalogue_router)
    app.include_router(commercial_router)
    app.include_router(fulfillment_router)
    app.include_router(funding_router)
    app.include_router(aftersales_router)
    app.include_router(retention_router)
    app.include_router(reports_router)
    app.include_router(engagement_router)
    app.include_router(jobs_router)
    app.include_router(fleet_router)
    app.include_router(evidence_router)
    app.include_router(sharing_router)
    app.include_router(integrations_router)
    app.include_router(operations_router)
    app.include_router(branch_rules_router)
    app.include_router(privacy_router)
    app.include_router(worklists_router)
    configure_access(app, require_login=mode == "production")
    allowed_origins = [
        origin.strip().rstrip("/")
        for origin in (setting("CORS_ALLOWED_ORIGINS") or "").split(",")
        if origin.strip()
    ]
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "If-Match", "Idempotency-Key", "X-Fieldwork-Scope",
                           "X-CSRF-Token", "X-Fieldwork-Search"],
            expose_headers=["ETag", "X-Request-ID"],
        )
    app.middleware("http")(log_api_request)

    @app.exception_handler(ApplicationError)
    async def application_error(request, error):
        code = error.detail.get("code") if isinstance(error.detail, dict) else None
        if error.status_code == 409 and code in CONFLICTS:
            request.state.conflict_code = code
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @app.exception_handler(PyMongoError)
    async def database_error(_request, _error):
        return JSONResponse(status_code=503, content={"detail": "Database unavailable. Try again."})

    return app


app = create_app()

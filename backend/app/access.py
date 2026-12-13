import hashlib
import re
from datetime import timedelta
from secrets import compare_digest, token_urlsafe
from typing import Literal
from urllib.parse import urlsplit

import httpx
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.oidc.core import CodeIDToken
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from .branch_rules import verify_advisors
from .commands import event, now, transaction
from .policy import membership
from .settings import setting
from .worklists import WORKLIST_PERMISSIONS
from .workspace import (
    SCOPE,
    Advisor,
    Text,
    current_actor,
    current_scope,
    new_record,
    request_id,
)

router = APIRouter(prefix="/api/v1/access")
SESSION = "__Host-fieldwork"
LOGIN = "__Host-fieldwork-login"
SIGNATURES = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]
SETTINGS = ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "FIELDWORK_WEB_ORIGIN")
READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def required_permission(path, method):
    parts = path.removeprefix("/api/v1/").strip("/").split("/")
    family, *rest = parts
    read = method in READ_METHODS
    if family == "worklists":
        return WORKLIST_PERMISSIONS.get(rest[0]) if read and len(rest) == 1 else None
    if family == "access":
        return "session" if rest == ["session"] or rest == ["logout"] else "identity.admin"
    if family == "integrations":
        return "integrations.read"
    if family == "workspace" and rest == ["options"] and read:
        return "session"
    if family in {"workspace", "queue"}:
        return "sales.read"
    if family == "exports" or (family == "jobs" and rest[-1:] == ["download"]):
        return "reports.export"
    if family == "imports":
        return "sales.write"
    if family == "jobs":
        return "session"
    if family == "privacy":
        if rest[-1:] in (["erase"], ["retry-purge"]):
            return "privacy.erase"
        return "privacy.read" if read else "privacy.manage"
    if family == "branch-rules":
        return "branch.rules.read" if read else "branch.rules.write"
    if family == "audit":
        return "audit.read"
    if family == "operations":
        return "operations.read"
    if family == "reports":
        return "reports.read"
    if family == "catalogue":
        return "catalogue.read" if read else "catalogue.write"
    if family in {"stock", "stock-transfers"}:
        return "stock.read" if read else "stock.write"
    if (family == "enquiries" and rest[-1:] == ["handoff"]) or (family == "customers" and "shares" in rest[1:]):
        return "customers.share"
    if family in {"enquiries", "customers", "test-drives", "fleet-accounts"}:
        return "sales.read" if read else "sales.write"
    if family == "deals" and rest[-1:] == ["receipts"]:
        return "payments.read"
    if family == "deals":
        return "sales.read" if read else "sales.write"
    if family == "quotes":
        if rest[-1:] in (["approve"], ["reject"]):
            return "quote.approve"
        return "sales.read" if read else "sales.write"
    if family in {"receipts", "receipt-expectations"}:
        return "payments.write"
    if family == "deposit-waivers":
        return "quote.approve"
    if family == "bookings":
        action = rest[1] if len(rest) > 1 else None
        if action == "evidence":
            return "documents.read" if read else "documents.write"
        if action == "dependencies":
            return "finance.read"
        if action == "funding":
            return "finance.funding" if not read else None
        if action in {"finance", "finance-consents", "insurance", "trade-ins"}:
            return "finance.write"
        if action in {"receipts", "refund"}:
            return "payments.write"
        if action == "allocate":
            return "allocation.write"
        if action == "cancel":
            return "booking.cancel"
        if action == "checks":
            if read:
                return "sales.read"
            return {"inspection": "inspection.write", "insurance": "finance.write",
                    "registration": "delivery.write"}.get(rest[-1])
        if action == "deliveries":
            return "delivery.write"
        return "sales.read" if read else "sales.write"
    if family == "evidence":
        return "documents.read"
    if family == "deliveries":
        return "delivery.reverse"
    if family in {"finance", "trade-ins"}:
        return "finance.write"
    if family == "ownerships" and rest[-1:] == ["transfer"]:
        return "ownership.transfer" if not read else None
    if family in {"aftersales", "service-requests", "ownerships"}:
        return "service.read" if read else "service.write"
    return None


def normalize_origin(value):
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Use an absolute HTTPS URL for the OIDC issuer and application origin.")
    return value.rstrip("/")


def configure_access(app: FastAPI, require_login=False):
    values = {name: setting(name) for name in SETTINGS}
    if (require_login or any(values.values())) and not all(values.values()):
        raise RuntimeError("Configure all four OIDC and application origin settings.")
    app.state.access = None
    if all(values.values()):
        app.state.access = {
            "issuer": normalize_origin(values["OIDC_ISSUER"]),
            "origin": normalize_origin(values["FIELDWORK_WEB_ORIGIN"]),
            "client": values["OIDC_CLIENT_ID"], "secret": values["OIDC_CLIENT_SECRET"],
        }
        if urlsplit(app.state.access["origin"]).path:
            raise RuntimeError("FIELDWORK_WEB_ORIGIN must contain only the scheme, host and optional port.")

    app.include_router(router)

    @app.middleware("http")
    async def enforce(request: Request, call_next):
        identifier = token_urlsafe(12)
        rid = request_id.set(identifier)
        scope_token = actor_token = membership_token = None

        def failure(status, message, scope_lost=False):
            headers = {"X-Request-ID": identifier, "Cache-Control": "no-store"}
            if scope_lost:
                headers["X-Fieldwork-Access"] = "revoked"
            return JSONResponse({"detail": message}, status_code=status, headers=headers)

        try:
            config = app.state.access
            path = request.url.path
            public = {
                "/api/v1/health", "/api/v1/health/live", "/api/v1/health/ready", "/api/v1/access/start", "/api/v1/access/callback", "/api/v1/access/mode",
            }
            provider_callback = request.method == "POST" and re.fullmatch(
                r"/api/v1/integrations/(payment|lender|workshop|stock|lead)/events", path,
            )
            if config and path.startswith("/api/v1/") and path not in public and not provider_callback:
                db = app.state.db
                cookie = request.cookies.get(SESSION)
                session = await db.web_sessions.find_one({"token": token_hash(cookie), "expires_at": {"$gt": now()}}) if cookie else None
                if not session:
                    return failure(401, "Sign in to continue.")
                eligibility = {"subject": session["subject"], "issuer": config["issuer"], "active": True}
                selected = request.headers.get("X-Fieldwork-Scope")
                if path == "/api/v1/access/session" or not selected:
                    grants = await db.memberships.find(eligibility).sort(
                        [("organization_id", 1), ("branch_id", 1)],
                    ).limit(100 if path == "/api/v1/access/session" else 1).to_list()
                else:
                    grants = []
                if selected:
                    organization, separator, branch = selected.partition("/")
                    grant = await db.memberships.find_one(
                        {**eligibility, "organization_id": organization, "branch_id": branch},
                    ) if separator and organization and branch and "/" not in branch else None
                    if not grant:
                        return failure(404, "This workspace is unavailable.", scope_lost=True)
                    if path == "/api/v1/access/session" and not any(scope_name(item) == selected for item in grants):
                        grants.append(grant)
                else:
                    if not grants:
                        return failure(403, "This workspace is unavailable.", scope_lost=True)
                    grant = grants[0]
                if grant.get("record_scope") == "Assigned" and not grant.get("advisor"):
                    return failure(403, "This workspace is unavailable.", scope_lost=True)
                permission = required_permission(path, request.method)
                if permission != "session" and (not permission or permission not in grant["permissions"]):
                    try:
                        await db.audit_events.insert_one(new_record(
                            event="access.denied", actor=session["subject"], request_id=identifier,
                            category=path.removeprefix("/api/v1/").partition("/")[0][:30],
                            method=request.method,
                        ) | {field: grant[field] for field in SCOPE})
                    except PyMongoError:
                        pass
                    return failure(403, "This action is unavailable.")
                if request.method not in READ_METHODS:
                    supplied = request.headers.get("X-CSRF-Token", "")
                    if request.headers.get("Origin") != config["origin"] or not compare_digest(supplied.encode(), session["csrf"].encode()):
                        return failure(403, "Refresh your session before making this change.")
                request.state.session = session
                request.state.grant = grant
                request.state.grants = grants
                scope_token = current_scope.set({field: grant[field] for field in SCOPE})
                actor_token = current_actor.set(session["subject"])
                membership_token = membership.set(grant)
            elif not config and path.startswith("/api/v1/") and request.method not in READ_METHODS:
                origin = request.headers.get("Origin")
                if origin and urlsplit(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
                    return failure(403, "The development workspace accepts requests from loopback.")
            response = await call_next(request)
            response.headers["X-Request-ID"] = identifier
            if path.startswith("/api/v1/"):
                response.headers["Cache-Control"] = "no-store"
            return response
        except PyMongoError:
            return failure(503, "Database unavailable. Try again.")
        finally:
            if membership_token is not None:
                membership.reset(membership_token)
            if actor_token is not None:
                current_actor.reset(actor_token)
            if scope_token is not None:
                current_scope.reset(scope_token)
            request_id.reset(rid)


async def issuer_metadata(config):
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get(config["issuer"] + "/.well-known/openid-configuration")
        response.raise_for_status()
        metadata = response.json()
    if metadata.get("issuer") != config["issuer"]:
        raise ValueError("Issuer discovery mismatch")
    for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        normalize_origin(metadata[field])
    return metadata


def oidc_client(config):
    return AsyncOAuth2Client(config["client"], config["secret"], scope="openid",
        code_challenge_method="S256", redirect_uri=config["origin"] + "/api/v1/access/callback", timeout=8)


def scope_name(grant):
    return grant["organization_id"] + "/" + grant["branch_id"]


@router.get("/mode")
async def mode(request: Request):
    return {"requires_login": request.app.state.access is not None}


@router.get("/session")
async def session_details(request: Request):
    if not request.app.state.access:
        return {"requires_login": False}
    return {"requires_login": True, "csrf": request.state.session["csrf"], "scope": scope_name(request.state.grant),
            "scopes": [scope_name(grant) for grant in request.state.grants], "permissions": request.state.grant["permissions"],
            "record_scope": request.state.grant.get("record_scope", "Branch"),
            "advisor": request.state.grant.get("advisor")}


@router.get("/start")
async def start_login(request: Request):
    config = request.app.state.access
    if not config:
        raise HTTPException(404, "Sign-in is unavailable.")
    try:
        metadata = await issuer_metadata(config)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise HTTPException(503, "The identity provider is unavailable.") from exc
    state, verifier, nonce = (token_urlsafe(48) for _ in range(3))
    async with oidc_client(config) as client:
        url, _ = client.create_authorization_url(metadata["authorization_endpoint"], state=state,
                                                  code_verifier=verifier, nonce=nonce)
    await request.app.state.db.login_attempts.insert_one(
        {"token": token_hash(state), "verifier": verifier, "nonce": nonce, "expires_at": now() + timedelta(minutes=5)},
    )
    response = RedirectResponse(url, status_code=303)
    response.set_cookie(LOGIN, state, secure=True, httponly=True, samesite="lax", max_age=300, path="/")
    return response


@router.get("/callback")
async def finish_login(request: Request, code: str, state: str):
    config = request.app.state.access
    login_cookie = request.cookies.get(LOGIN, "")
    if not config or not re.fullmatch(r"[A-Za-z0-9_-]{64}", state) or not compare_digest(login_cookie.encode(), state.encode()):
        raise HTTPException(401, "Sign-in could not be verified. Start a new session.")
    db = request.app.state.db
    attempt = await db.login_attempts.find_one_and_delete({"token": token_hash(state), "expires_at": {"$gt": now()}})
    if not attempt:
        raise HTTPException(401, "Sign-in expired. Start a new session.")
    try:
        metadata = await issuer_metadata(config)
        async with oidc_client(config) as client:
            token = await client.fetch_token(metadata["token_endpoint"], code=code, code_verifier=attempt["verifier"])
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.get(metadata["jwks_uri"])
            response.raise_for_status()
        decoded = jwt.decode(token["id_token"], KeySet.import_key_set(response.json()), algorithms=SIGNATURES)
        claims = CodeIDToken(decoded.claims, decoded.header, options={
            "iss": {"essential": True, "value": config["issuer"]}, "aud": {"essential": True, "value": config["client"]},
        }, params={"client_id": config["client"], "nonce": attempt["nonce"], "access_token": token.get("access_token")})
        claims.validate(leeway=30)
        if isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and claims.get("azp") != config["client"]:
            raise ValueError("Authorized party mismatch")
    except (OAuthError, JoseError, httpx.HTTPError, KeyError, ValueError) as exc:
        raise HTTPException(401, "The identity provider could not verify this sign-in.") from exc
    grant = await db.memberships.find_one({"subject": claims["sub"], "issuer": config["issuer"], "active": True})
    if not grant:
        raise HTTPException(403, "This workspace is unavailable.")
    session = token_urlsafe(48)
    await db.web_sessions.insert_one({"token": token_hash(session), "subject": claims["sub"], "csrf": token_urlsafe(32),
                                      "expires_at": now() + timedelta(hours=8)})
    response = RedirectResponse(config["origin"] + "/", status_code=303)
    response.delete_cookie(LOGIN, path="/", secure=True, httponly=True, samesite="lax")
    response.set_cookie(SESSION, session, secure=True, httponly=True, samesite="lax", max_age=28800, path="/")
    return response


@router.post("/logout")
async def logout(request: Request):
    if request.app.state.access:
        await request.app.state.db.web_sessions.delete_one({"token": request.state.session["token"]})
    response = JSONResponse({"signed_out": True})
    response.delete_cookie(SESSION, path="/", secure=True, httponly=True, samesite="lax")
    return response


@router.get("/memberships")
async def memberships(request: Request):
    if not request.app.state.access:
        raise HTTPException(404, "Memberships are unavailable.")
    grant = request.state.grant
    cursor = request.app.state.db.memberships.find(
        {"issuer": grant["issuer"], "organization_id": grant["organization_id"]},
        {"_id": 0, "subject": 1, "organization_id": 1, "branch_id": 1, "permissions": 1, "active": 1,
         "record_scope": 1, "advisor": 1},
    ).sort([("branch_id", 1), ("subject", 1)]).limit(100)
    return [row async for row in cursor]


class Membership(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: Text
    branch_id: Text
    permissions: set[Text] = Field(max_length=30)
    active: bool
    record_scope: Literal["Branch", "Assigned"] = "Branch"
    advisor: Advisor | None = None


PERMISSIONS = {
    "identity.admin", "sales.read", "sales.write", "stock.read", "stock.write", "catalogue.read", "catalogue.write",
    "reports.read", "reports.export", "payments.read", "payments.write", "quote.approve", "allocation.write",
    "booking.cancel", "inspection.write", "delivery.write", "delivery.reverse", "ownership.transfer", "finance.read",
    "finance.write", "finance.funding", "service.read", "service.write", "documents.read", "documents.write", "delivery.evidence", "customers.share", "integrations.read", "audit.read", "operations.read", "branch.rules.read", "branch.rules.write", "privacy.read", "privacy.manage", "privacy.erase",
}


@router.put("/memberships")
async def save_membership(data: Membership, request: Request):
    if not request.app.state.access:
        raise HTTPException(404, "Memberships are unavailable.")
    if not data.permissions <= PERMISSIONS or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", data.branch_id):
        raise HTTPException(422, "Choose supported permissions and a valid branch identifier.")
    if data.record_scope == "Assigned" and not data.advisor:
        raise HTTPException(422, "An assigned-record membership needs an advisor.")
    db = request.app.state.db
    owner = {field: request.state.grant[field] for field in ("issuer", "organization_id")}
    address = {**owner, "subject": data.subject, "branch_id": data.branch_id}

    async def save(session):
        if data.active and data.advisor:
            await verify_advisors(db, [data.advisor], session, branch=data.branch_id)
        await db.organization_guards.update_one(owner, {"$inc": {"revision": 1}}, upsert=True, session=session)
        previous = await db.memberships.find_one(address, session=session)
        loses_admin = previous and previous["active"] and "identity.admin" in previous["permissions"] and (
            not data.active or "identity.admin" not in data.permissions
        )
        if loses_admin and await db.memberships.count_documents(
            {**owner, "active": True, "permissions": "identity.admin",
             "$or": [{"subject": {"$ne": data.subject}}, {"branch_id": {"$ne": data.branch_id}}]}, session=session,
        ) == 0:
            raise HTTPException(409, "Keep at least one active organization administrator.")
        changes = {"active": data.active, "permissions": sorted(data.permissions), "record_scope": data.record_scope,
                   "advisor": data.advisor, "updated_at": now()}
        await db.memberships.update_one(address, {"$set": changes}, upsert=True, session=session)
        await event(db, "membership.changed", data.branch_id, current_actor.get(), session, active=data.active,
                    changes={"fields": ["active", "permissions", "record_scope", "advisor"]})
        return {**address, **changes}

    return await transaction(db, save)


@router.get("/permissions")
async def available_permissions():
    return sorted(PERMISSIONS)

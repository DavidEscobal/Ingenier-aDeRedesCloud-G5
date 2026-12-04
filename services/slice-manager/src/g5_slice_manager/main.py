"""Slice Manager: intención del usuario, autorización con IAM y delegación al platform-manager.

Flujo (D-12): el usuario llama con su token; IAM dice quién es y si puede crear en el curso;
el Slice Manager llama al platform-manager con un token de servicio propio y guarda la relación
slice → dueño/curso. El platform-manager ejecuta y conserva el estado real del slice.
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .guest import GuestAccess, with_guest
from .placement import DECISION_STATUSES, DECISIONS, PROVIDERS, Planner


class Health(BaseModel):
    service: Literal["slice-manager"] = "slice-manager"
    status: Literal["ok"] = "ok"


class Features(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slice_lifecycle: bool = False
    persistence: bool = False
    iam: bool = True
    queue: bool = False
    linux_r2: bool = False
    openstack: bool = False
    placement: bool = False


class Capabilities(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    service: Literal["slice-manager"] = "slice-manager"
    api_version: Literal["v1"] = "v1"
    phase: Literal["bootstrap"] = "bootstrap"
    features: Features


class SliceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    spec: dict[str, Any] = Field(description="Especificación del slice (formato del platform-manager)")
    zone: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$",
                             description="Zona de disponibilidad (R4-I-04); sin ella, cualquier host del proveedor")
    guest: GuestAccess | None = Field(default=None, description="Acceso a las VMs Ubuntu y Alpine (Ex2); solo viaja el hash")


class SliceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any] = Field(description="Especificación completa del slice editado (formato del platform-manager). "
                                             "Nombre, proveedor y credenciales se conservan del slice desplegado.")
    zone: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$",
                             description="Zona de disponibilidad para las VMs nuevas")


class PlacementPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    spec: dict[str, Any] = Field(description="Especificación compilada del slice (la misma que se desplegaría)")
    zone: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class Accepted(BaseModel):
    slice_id: str
    operation_id: str
    status: str
    placement: dict[str, Any] | None = Field(default=None, description="Decisión del VM Placement (R4)")


class SliceView(BaseModel):
    id: str
    name: str | None
    provider: str
    status: str
    course_id: str
    owner_id: str
    owner: str
    created_at: float


class SliceEvent(BaseModel):
    seq: int
    event: str | None = None
    detail: str | None = None
    timestamp: float | None = None


class VmView(BaseModel):
    name: str
    image: str | None = None
    vcpus: int | None = None
    memory_mb: int | None = None
    disk_gb: float | None = None   # admite 2.5 (Anexo del Ex2: Ubuntu 20.04 con 2,5 GB)
    host: str | None = None
    networks: list[str] = []


class SliceDetail(SliceView):
    vms: list[VmView] = []
    placement: dict[str, Any] | None = None
    events: list[SliceEvent]
    assignable: bool = False
    can_manage: bool = False
    spec: dict[str, Any] | None = Field(default=None, description="Especificación vigente sin credenciales (solo dueño o "
                                                                   "admin), base para editar el slice desplegado")


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")


class Person(BaseModel):
    id: str
    username: str
    display_name: str


class Console(BaseModel):
    url: str
    provider: str
    vm: str


class UserView(BaseModel):
    id: str
    username: str
    role: Literal["admin", "professor", "student"]
    active: bool


def origin(name, default):
    url = os.getenv(name, default).rstrip("/")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username
            or parts.password or parts.query or parts.fragment or parts.path not in {"", "/"}):
        raise ValueError(name + " must be an HTTP(S) origin")
    return url


class Registry:
    """Relación slice → dueño/curso. Fuente de verdad del Slice Manager (no del estado de ejecución)."""

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS slices(id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
            owner TEXT NOT NULL, course_id TEXT NOT NULL, name TEXT, provider TEXT NOT NULL, created_at REAL NOT NULL)""")
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(slices)")}
        if "iam_registered" not in columns:
            self.db.execute("ALTER TABLE slices ADD COLUMN iam_registered INTEGER NOT NULL DEFAULT 0")
        if "placement" not in columns:
            self.db.execute("ALTER TABLE slices ADD COLUMN placement TEXT")

    def add(self, sid, user, course_id, spec):
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO slices(id, owner_id, owner, course_id, name, provider, created_at) "
                            "VALUES(?,?,?,?,?,?,?)", (sid, user.id, user.username, course_id, spec.get("name"),
                                                      spec.get("provider", "linux"), time.time()))

    def set_placement(self, sid, summary):
        with self.lock:
            self.db.execute("UPDATE slices SET placement=? WHERE id=?", (json.dumps(summary), sid))

    def mark_registered(self, sid):
        with self.lock:
            self.db.execute("UPDATE slices SET iam_registered=1 WHERE id=?", (sid,))

    def mark_retired(self, sid):
        with self.lock:
            self.db.execute("UPDATE slices SET iam_registered=0 WHERE id=?", (sid,))

    def get(self, sid):
        with self.lock:
            row = self.db.execute("SELECT * FROM slices WHERE id=?", (sid,)).fetchone()
        return dict(row) if row else None

    def visible(self, user, assigned=()):
        assigned = list(assigned)
        with self.lock:
            if user.role == "admin":
                rows = self.db.execute("SELECT * FROM slices ORDER BY created_at").fetchall()
            else:
                marks = ",".join("?" * len(assigned))
                extra = f" OR id IN ({marks})" if assigned else ""
                rows = self.db.execute(f"SELECT * FROM slices WHERE owner_id=?{extra} ORDER BY created_at",
                                       (user.id, *assigned)).fetchall()
        return [dict(r) for r in rows]

    def close(self):
        self.db.close()


@asynccontextmanager
async def lifespan(app):
    iam_url = origin("IAM_URL", "http://127.0.0.1:8002")
    platform_url = os.getenv("PLATFORM_MANAGER_URL")
    app.state.platform_token = None
    app.state.registry = None
    if platform_url:
        platform_url = origin("PLATFORM_MANAGER_URL", platform_url)
        token_file = Path(os.environ["PLATFORM_TOKEN_FILE"])
        app.state.platform_token = token_file.read_text(encoding="utf-8").strip()
        if len(app.state.platform_token) < 32:
            raise ValueError("PLATFORM_TOKEN_FILE debe contener un token de servicio")
        app.state.registry = Registry(os.getenv("SLICE_DB_PATH", "state/slice/slices.db"))
    app.state.iam_service_token = None
    if os.getenv("IAM_SERVICE_TOKEN_FILE"):
        app.state.iam_service_token = Path(os.environ["IAM_SERVICE_TOKEN_FILE"]).read_text(encoding="utf-8").strip()
        if len(app.state.iam_service_token) < 32:
            raise ValueError("IAM_SERVICE_TOKEN_FILE debe contener un token de servicio")
    timeout = float(os.getenv("PLATFORM_TIMEOUT_SECONDS", "20"))
    # R4: con PLACEMENT_URL y MONITORING_URL el Slice Manager planifica cada slice; sin ellos se mantiene el
    # comportamiento anterior (servidor elegido a mano o reparto del adaptador / Nova).
    placement_url, monitoring_url = os.getenv("PLACEMENT_URL"), os.getenv("MONITORING_URL")
    async with httpx.AsyncClient(base_url=iam_url, timeout=3, trust_env=False, follow_redirects=False) as iam, \
            httpx.AsyncClient(base_url=platform_url or "http://platform.invalid", timeout=timeout,
                              trust_env=False, follow_redirects=False) as platform, \
            httpx.AsyncClient(base_url=origin("PLACEMENT_URL", placement_url) if placement_url else "http://placement.invalid",
                              timeout=5, trust_env=False, follow_redirects=False) as placement, \
            httpx.AsyncClient(base_url=origin("MONITORING_URL", monitoring_url) if monitoring_url else "http://monitoring.invalid",
                              timeout=5, trust_env=False, follow_redirects=False) as monitoring:
        app.state.iam = iam
        app.state.platform = platform if platform_url else None
        app.state.planner = None
        if placement_url and monitoring_url:
            tokens = []
            for name in ("PLACEMENT_TOKEN_FILE", "MONITORING_TOKEN_FILE"):
                value = Path(os.environ[name]).read_text(encoding="utf-8").strip()
                if len(value) < 32:
                    raise ValueError(name + " debe contener un token de servicio")
                tokens.append(value)
            policy = {"cpu_ratio": float(os.getenv("PLACEMENT_CPU_RATIO", "2.0")),
                      "cpu_limit": float(os.getenv("PLACEMENT_CPU_LIMIT", "0.85")),
                      "max_age_s": float(os.getenv("PLACEMENT_MAX_AGE_S", "15")),
                      "timeout_s": float(os.getenv("PLACEMENT_TIMEOUT_S", "1.0"))}
            app.state.planner = Planner(monitoring, placement, tokens[1], tokens[0], policy,
                                        platform if platform_url else None, app.state.platform_token,
                                        int(os.getenv("PLACEMENT_DISK_MARGIN_MB", "2048")))
        try:
            yield
        finally:
            if app.state.registry:
                app.state.registry.close()


bearer = HTTPBearer(auto_error=False)


async def iam_request(request, method, path, token=None, body=None):
    try:
        response = await request.app.state.iam.request(
            method, path, headers={"Authorization": "Bearer " + token} if token else {}, json=body)
    except httpx.RequestError:
        raise HTTPException(503, "iam_unavailable") from None
    if response.status_code in (401, 403):
        raise HTTPException(response.status_code, "not_authorized",
                            headers={"WWW-Authenticate": "Bearer"} if response.status_code == 401 else {})
    if response.status_code != 200:
        raise HTTPException(503, "iam_unavailable")
    try:
        return response.json()
    except ValueError:
        raise HTTPException(502, "iam_bad_response") from None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    allowed: bool
    action: str
    reason: str


def credentials_token(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "invalid_credentials", headers={"WWW-Authenticate": "Bearer"})
    return credentials.credentials


async def allowed(request, token, action, **scope):
    data = await iam_request(request, "POST", "/v1/iam/authorize", token, {"action": action, **scope})
    try:
        decision = Decision.model_validate(data)
    except ValidationError:
        raise HTTPException(502, "iam_bad_response") from None
    if decision.action != action:
        raise HTTPException(502, "iam_bad_response")
    return decision.allowed


async def authorize_platform(request: Request, token=Depends(credentials_token)):
    if not await allowed(request, token, "platform.read"):
        raise HTTPException(403, "not_authorized")


async def current_user(request: Request, token=Depends(credentials_token)) -> UserView:
    data = await iam_request(request, "GET", "/v1/auth/me", token)
    try:
        user = UserView.model_validate(data)
    except ValidationError:
        raise HTTPException(502, "iam_bad_response") from None
    if not user.active:
        raise HTTPException(403, "not_authorized")
    return user


def platform_ready(request):
    if request.app.state.platform is None:
        raise HTTPException(503, "platform_unavailable")
    return request.app.state.platform, request.app.state.registry


async def platform_call(request, method, path, body=None, key=None):
    client, _ = platform_ready(request)
    headers = {"Authorization": "Bearer " + request.app.state.platform_token}
    if key:
        headers["Idempotency-Key"] = key
    try:
        response = await client.request(method, path, headers=headers, json=body)
    except httpx.TimeoutException:
        raise HTTPException(504, "platform_timeout") from None
    except httpx.RequestError:
        raise HTTPException(503, "platform_unavailable") from None
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, "platform_bad_response") from None
    if response.status_code in (200, 201, 202):
        return data
    message = data.get("error") if isinstance(data, dict) else None
    if response.status_code == 400:
        raise HTTPException(422, "invalid_spec: " + str(message)[:300])
    if response.status_code in (409, 413):
        raise HTTPException(response.status_code, str(message)[:300] or "conflict")
    if response.status_code == 404:
        raise HTTPException(404, "not_found")
    if response.status_code in (401, 403):
        # Error de configuración del token de servicio: no es culpa del usuario.
        raise HTTPException(502, "platform_auth_error")
    raise HTTPException(503, "platform_unavailable")


def platform_key(user, key):
    # El platform-manager ve un único dueño (el servicio): se separan las claves por usuario.
    return hashlib.sha256((user.id + ":" + key).encode()).hexdigest()


IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=64,
                                       pattern=r"^[A-Za-z0-9_-]+$")]
SliceId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
VmName = Annotated[str, PathParam(pattern=r"^[a-z][a-z0-9-]{0,31}$")]


def owned(registry, sid, user):
    row = registry.get(sid)
    # 404 también para slices ajenos: no se revela su existencia.
    if not row or (user.role != "admin" and row["owner_id"] != user.id):
        raise HTTPException(404, "not_found")
    return row


async def readable(request, registry, sid, user, token, action="slice.read", resource=None):
    """Dueño o admin; si no, IAM decide sobre el recurso registrado (alumno asignado). Si no, 404."""
    row = registry.get(sid)
    if not row:
        raise HTTPException(404, "not_found")
    if user.role == "admin" or row["owner_id"] == user.id:
        return row
    if row["iam_registered"] and await allowed(request, token, action, resource_id=resource or sid):
        return row
    raise HTTPException(404, "not_found")


async def manageable(request, registry, sid, user, token, action):
    """Borrar o asignar: admin; o el profesor dueño, respetando la política del curso en IAM si está registrado."""
    row = owned(registry, sid, user)
    if user.role != "admin" and row["iam_registered"] and not await allowed(request, token, action, resource_id=sid):
        raise HTTPException(403, "not_authorized")
    return row


async def register_in_iam(request, row, user, spec):
    """Registro (idempotente) del slice y sus VMs en IAM. Solo slices de profesores: IAM exige profesor del curso."""
    token = request.app.state.iam_service_token
    if not token or user.role != "professor":
        return False
    vms = [v["name"] for v in spec.get("vms", []) if isinstance(v, dict) and isinstance(v.get("name"), str)]
    try:
        response = await request.app.state.iam.put(
            "/v1/iam/internal/slices/" + row, headers={"Authorization": "Bearer " + token},
            json={"id": row, "course_id": spec["__course"], "professor_id": user.id, "vms": vms})
    except httpx.RequestError:
        return False
    if response.status_code != 200:
        return False
    request.app.state.registry.mark_registered(row)
    return True


async def retire_if_deleted(request, row, status):
    """Cuando el motor confirma DELETED, se retira el slice de IAM (recurso, VMs y asignaciones). Idempotente."""
    token = request.app.state.iam_service_token
    if status != "DELETED" or not row["iam_registered"] or not token:
        return
    try:
        response = await request.app.state.iam.delete("/v1/iam/internal/slices/" + row["id"],
                                                      headers={"Authorization": "Bearer " + token})
    except httpx.RequestError:
        return  # se reintenta en la próxima consulta
    if response.status_code == 200:
        request.app.state.registry.mark_retired(row["id"])
        row["iam_registered"] = 0


async def iam_passthrough(request, method, path, token, body=None):
    """Llamada a IAM con el token del usuario conservando 403/404/409 (asignaciones)."""
    try:
        response = await request.app.state.iam.request(method, path, headers={"Authorization": "Bearer " + token}, json=body)
    except httpx.RequestError:
        raise HTTPException(503, "iam_unavailable") from None
    if response.status_code == 401:
        raise HTTPException(401, "invalid_credentials", headers={"WWW-Authenticate": "Bearer"})
    if response.status_code in (403, 404, 409):
        detail = None
        try:
            detail = response.json().get("detail")
        except ValueError:
            pass
        messages = {"student_not_in_course": "El alumno no está matriculado en el curso del slice",
                    "slice_assignment_required": "Primero hay que asignar el slice"}
        raise HTTPException(response.status_code, messages.get(detail, detail if isinstance(detail, str) else "not_authorized"))
    if response.status_code != 200:
        raise HTTPException(503, "iam_unavailable")
    return response.json()


def view(row, status):
    return SliceView(id=row["id"], name=row["name"], provider=row["provider"], status=status,
                     course_id=row["course_id"], owner_id=row["owner_id"], owner=row["owner"],
                     created_at=row["created_at"])


app = FastAPI(
    title="G5 Slice Manager", version="0.3.0", lifespan=lifespan,
    description="Intención y autorización de slices; delega la ejecución en el platform-manager.",
)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Sin el campo "input": el cuerpo puede traer la contraseña de las VMs y no se devuelve ni se registra.
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(e["loc"]), "type": e["type"], "msg": e["msg"]} for e in exc.errors()]})


@app.get("/metrics", response_class=PlainTextResponse, tags=["observabilidad"],
         description="Decisiones del VM Placement en formato Prometheus (solo red interna).")
def metrics():
    lines = ["# HELP g5_placement_decisions_total Decisiones del VM Placement por proveedor y resultado",
             "# TYPE g5_placement_decisions_total counter"]
    counts = {(p, s): 0 for p in PROVIDERS for s in DECISION_STATUSES}   # series en 0 desde el arranque
    counts.update(DECISIONS)
    lines += ['g5_placement_decisions_total{provider="%s",status="%s"} %d' % (p, s, n)
              for (p, s), n in sorted(counts.items())]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.get("/healthz", response_model=Health, tags=["health"])
def health() -> Health:
    return Health()


@app.get("/readyz", response_model=Health, tags=["health"])
async def ready(request: Request) -> Health:
    data = await iam_request(request, "GET", "/readyz")
    if data != {"service": "iam", "status": "ok"}:
        raise HTTPException(502, "iam_bad_response")
    return Health()


@app.get("/v1/capabilities", response_model=Capabilities, tags=["platform"], dependencies=[Depends(authorize_platform)])
def capabilities(request: Request) -> Capabilities:
    on = request.app.state.platform is not None
    return Capabilities(features=Features(slice_lifecycle=on, persistence=on, queue=on, openstack=on, linux_r2=on,
                                          placement=request.app.state.planner is not None))


@app.post("/v1/slices", response_model=Accepted, status_code=202, tags=["slices"])
async def create_slice(body: SliceCreate, request: Request, key: IdempotencyKey,
                       token=Depends(credentials_token), user: UserView = Depends(current_user)) -> Accepted:
    platform_ready(request)
    if not await allowed(request, token, "slice.create", course_id=body.course_id):
        raise HTTPException(403, "not_authorized")
    submit = lambda spec: platform_call(request, "POST", "/v1/slices", spec, platform_key(user, key))
    planner, summary = request.app.state.planner, None
    spec = with_guest(body.spec, body.guest, user.id + ":" + key)   # contraseña -> hash; el texto plano no sigue
    vms = spec.get("vms")
    if spec.get("provider") == "auto":   # el VM Placement elige también la plataforma (LAB7, modo automático)
        if not planner:
            raise HTTPException(409, "El modo automático de plataforma requiere el VM Placement activo")
        if not isinstance(vms, list) or not vms or any(isinstance(v, dict) and "worker" in v for v in vms):
            raise HTTPException(422, "invalid_spec: el modo automático necesita VMs sin worker asignado")
        job, summary = await planner.admit_auto(spec, body.zone, submit)
        spec = dict(spec, provider=summary["provider"])
    elif planner and isinstance(vms, list) and vms and not any(isinstance(v, dict) and "worker" in v for v in vms):
        job, summary = await planner.admit(spec, body.zone, submit)
    else:
        if body.zone:
            raise HTTPException(409, "La zona de disponibilidad requiere el VM Placement activo")
        job = await submit(spec)
    try:
        accepted = Accepted(slice_id=job["slice_id"], operation_id=job["id"], status=job["status"], placement=summary)
    except (KeyError, TypeError, ValidationError):
        raise HTTPException(502, "platform_bad_response") from None
    request.app.state.registry.add(accepted.slice_id, user, body.course_id, spec)
    if summary:
        request.app.state.registry.set_placement(accepted.slice_id, summary)
    await register_in_iam(request, accepted.slice_id, user, dict(spec, __course=body.course_id))
    return accepted


@app.post("/v1/placements/preview", tags=["placement"])
async def placement_preview(body: PlacementPreviewRequest, request: Request, token=Depends(credentials_token),
                            user: UserView = Depends(current_user)) -> dict[str, Any]:
    """Vista previa del VM Placement (R4): con el monitoreo de este momento, dónde quedaría cada VM del slice y por
    qué se descartan servidores, sin reservar ni desplegar. El resultado real puede variar si la carga cambia."""
    if not await allowed(request, token, "slice.create", course_id=body.course_id):
        raise HTTPException(403, "not_authorized")
    planner = request.app.state.planner
    if not planner:
        raise HTTPException(409, "El VM Placement no está activo")
    vms = body.spec.get("vms")
    if not isinstance(vms, list) or not vms or not all(isinstance(v, dict) for v in vms):
        raise HTTPException(422, "invalid_spec: el slice necesita al menos una VM")
    if any("worker" in v for v in vms):
        raise HTTPException(422, "invalid_spec: con worker asignado a mano no interviene el VM Placement")
    return await planner.preview(body.spec, body.zone)


@app.get("/v1/slices", response_model=list[SliceView], tags=["slices"])
async def list_slices(request: Request, token=Depends(credentials_token),
                      user: UserView = Depends(current_user)) -> list[SliceView]:
    _, registry = platform_ready(request)
    assigned = []
    if user.role != "admin":
        resources = await iam_request(request, "GET", "/v1/iam/resources", token)
        assigned = [r["id"] for r in resources or [] if isinstance(r, dict) and r.get("kind") == "slice"]
    rows = registry.visible(user, assigned)
    if not rows:
        return []
    states = {s["id"]: s["status"] for s in await platform_call(request, "GET", "/v1/slices")}
    for r in rows:
        await retire_if_deleted(request, r, states.get(r["id"]))
    return [view(r, states.get(r["id"], "UNKNOWN")) for r in rows]


@app.get("/v1/slices/{slice_id}", response_model=SliceDetail, tags=["slices"])
async def get_slice(slice_id: SliceId, request: Request, token=Depends(credentials_token),
                    user: UserView = Depends(current_user)) -> SliceDetail:
    _, registry = platform_ready(request)
    row = await readable(request, registry, slice_id, user, token)
    state = await platform_call(request, "GET", "/v1/slices/" + slice_id)
    events = await platform_call(request, "GET", "/v1/slices/%s/events" % slice_id)
    recent = [SliceEvent(**{k: e.get(k) for k in ("seq", "event", "detail", "timestamp")})
              for e in reversed(events[:50])] if isinstance(events, list) else []
    spec = state.get("spec") if isinstance(state.get("spec"), dict) else {}
    vms = [VmView(name=v["name"], image=v.get("image_name") or v.get("image"), vcpus=v.get("vcpus"), memory_mb=v.get("memory_mb"),
                  disk_gb=v.get("disk_gb"), host=v.get("host") or v.get("worker"), networks=[n.get("network") for n in v.get("nics", []) if n.get("network")])
           for v in spec.get("vms", []) if isinstance(v, dict) and v.get("name")]
    await retire_if_deleted(request, row, state.get("status"))
    manage = user.role == "admin" or row["owner_id"] == user.id
    return SliceDetail(**view(row, state.get("status", "UNKNOWN")).model_dump(), vms=vms, events=recent,
                       assignable=bool(row["iam_registered"]) and manage, can_manage=manage,
                       spec={k: v for k, v in spec.items() if k != "guest"} if manage and spec else None,
                       placement=json.loads(row["placement"]) if row.get("placement") else None)


@app.delete("/v1/slices/{slice_id}", response_model=Accepted, status_code=202, tags=["slices"])
async def delete_slice(slice_id: SliceId, request: Request, key: IdempotencyKey, token=Depends(credentials_token),
                       user: UserView = Depends(current_user)) -> Accepted:
    _, registry = platform_ready(request)
    await manageable(request, registry, slice_id, user, token, "slice.delete")
    job = await platform_call(request, "DELETE", "/v1/slices/" + slice_id, key=platform_key(user, key))
    try:
        return Accepted(slice_id=slice_id, operation_id=job["id"], status=job["status"])
    except (KeyError, TypeError, ValidationError):
        raise HTTPException(502, "platform_bad_response") from None


@app.put("/v1/slices/{slice_id}", response_model=Accepted, status_code=202, tags=["slices"])
async def update_slice(slice_id: SliceId, body: SliceUpdate, request: Request, key: IdempotencyKey,
                       token=Depends(credentials_token), user: UserView = Depends(current_user)) -> Accepted:
    """Edita un slice desplegado (R1B-I-13): agregar o quitar VMs y enlaces, o cambiar reglas. Las VMs nuevas
    pasan por el VM Placement; las existentes conservan su servidor."""
    _, registry = platform_ready(request)
    row = await manageable(request, registry, slice_id, user, token, "slice.update")
    state = await platform_call(request, "GET", "/v1/slices/" + slice_id)
    current = state.get("spec") if isinstance(state, dict) and isinstance(state.get("spec"), dict) else {}
    spec = dict(body.spec)
    vms = spec.get("vms")
    if not isinstance(vms, list) or not vms or not all(isinstance(v, dict) and isinstance(v.get("name"), str) for v in vms):
        raise HTTPException(422, "invalid_spec: se requiere la lista de VMs con nombre")
    if spec.get("provider", current.get("provider")) != current.get("provider"):
        raise HTTPException(409, "No se puede cambiar el proveedor de un slice desplegado")
    spec.update(name=current.get("name"), provider=current.get("provider"))
    spec.pop("guest", None)
    if current.get("guest"):   # las credenciales (solo el hash) no viajan desde el navegador
        spec["guest"] = current["guest"]
    before = {v["name"]: v for v in current.get("vms", []) if isinstance(v, dict) and v.get("name")}
    spec["vms"] = [dict(v) for v in vms]
    for vm in spec["vms"]:
        if vm["name"] in before:
            for field in ("host", "zone"):
                if before[vm["name"]].get(field):
                    vm[field] = before[vm["name"]][field]
                else:
                    vm.pop(field, None)
    new = {vm["name"] for vm in spec["vms"] if vm["name"] not in before and not vm.get("host")}
    submit = lambda s: platform_call(request, "PUT", "/v1/slices/" + slice_id, s, platform_key(user, key))
    planner, summary = request.app.state.planner, None
    if new:
        if not planner:
            raise HTTPException(409, "Las VMs nuevas necesitan servidor: el VM Placement no está activo")
        job, summary = await planner.admit_new(spec, new, body.zone, submit)
    else:
        job = await submit(spec)
    try:
        accepted = Accepted(slice_id=slice_id, operation_id=job["id"], status=job["status"], placement=summary)
    except (KeyError, TypeError, ValidationError):
        raise HTTPException(502, "platform_bad_response") from None
    if summary:
        registry.set_placement(slice_id, summary)
    if row["iam_registered"]:   # IAM conoce las VMs del slice (consolas de alumnos asignados)
        await register_in_iam(request, slice_id, user, dict(spec, __course=row["course_id"]))
    return accepted


@app.post("/v1/slices/{slice_id}/vms/{vm}/console", response_model=Console, tags=["slices"])
async def vm_console(slice_id: SliceId, vm: VmName, request: Request, token=Depends(credentials_token),
                     user: UserView = Depends(current_user)) -> Console:
    """URL de consola (noVNC con token de Nova, de vida corta): dueño, admin o alumno asignado a la VM (IAM)."""
    _, registry = platform_ready(request)
    await readable(request, registry, slice_id, user, token, "vm.console", f"{slice_id}-{vm}")
    # ttl: en Linux es la vida del túnel VNC (máx. 600 s); OpenStack lo ignora (token de Nova).
    data = await platform_call(request, "POST", "/v1/slices/%s/vms/%s/console" % (slice_id, vm), {"ttl": 600})
    url = data.get("url") if isinstance(data, dict) else None
    if not isinstance(url, str) or not url:
        raise HTTPException(502, "platform_bad_response")
    return Console(url=url, provider=data.get("provider", "unknown"), vm=vm)



@app.get("/v1/slices/{slice_id}/assignments", response_model=list[Person], tags=["assignments"])
async def list_assignments(slice_id: SliceId, request: Request, token=Depends(credentials_token),
                           user: UserView = Depends(current_user)) -> list[Person]:
    _, registry = platform_ready(request)
    row = owned(registry, slice_id, user)
    if not row["iam_registered"]:
        return []
    return await iam_passthrough(request, "GET", f"/v1/iam/resources/{slice_id}/assignments", token)


@app.post("/v1/slices/{slice_id}/assignments", response_model=list[Person], tags=["assignments"])
async def assign(slice_id: SliceId, body: Assignment, request: Request, token=Depends(credentials_token),
                 user: UserView = Depends(current_user)) -> list[Person]:
    """Asigna el slice y todas sus VMs a un alumno del curso (IAM valida rol, curso y permiso slice.assign)."""
    _, registry = platform_ready(request)
    row = owned(registry, slice_id, user)
    if not row["iam_registered"]:
        raise HTTPException(409, "Este slice no admite asignaciones (lo creó un admin o es anterior a esta función)")
    state = await platform_call(request, "GET", "/v1/slices/" + slice_id)
    vms = [v["name"] for v in (state.get("spec") or {}).get("vms", []) if isinstance(v, dict) and v.get("name")]
    await iam_passthrough(request, "PUT", f"/v1/iam/resources/{slice_id}/assignments/{body.user_id}", token)
    for vm in vms:
        await iam_passthrough(request, "PUT", f"/v1/iam/resources/{slice_id}-{vm}/assignments/{body.user_id}", token)
    return await iam_passthrough(request, "GET", f"/v1/iam/resources/{slice_id}/assignments", token)


@app.delete("/v1/slices/{slice_id}/assignments/{user_id}", response_model=list[Person], tags=["assignments"])
async def unassign(slice_id: SliceId, user_id: Annotated[str, PathParam(pattern=r"^[a-zA-Z0-9_-]{1,64}$")],
                   request: Request, token=Depends(credentials_token), user: UserView = Depends(current_user)) -> list[Person]:
    _, registry = platform_ready(request)
    row = owned(registry, slice_id, user)
    if not row["iam_registered"]:
        raise HTTPException(409, "Este slice no admite asignaciones")
    # IAM retira también las asignaciones de las VMs hijas.
    await iam_passthrough(request, "DELETE", f"/v1/iam/resources/{slice_id}/assignments/{user_id}", token)
    return await iam_passthrough(request, "GET", f"/v1/iam/resources/{slice_id}/assignments", token)

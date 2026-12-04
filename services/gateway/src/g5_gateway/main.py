"""Gateway: own process, HTTP-only communication with Slice Manager."""
import logging
import math
import os
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from .auth import router, platform_access, iam_call, token
from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger("g5.gateway")


class Health(BaseModel):
    service: Literal["gateway"] = "gateway"
    status: Literal["ok"] = "ok"


class UpstreamHealth(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    service: Literal["slice-manager"]
    status: Literal["ok"]


class Readiness(Health):
    dependencies: dict[str, Literal["ok"]]


# Local representation of the HTTP contract; no imports from Slice Manager.
class Features(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slice_lifecycle: bool
    persistence: bool
    iam: bool
    queue: bool
    linux_r2: bool
    openstack: bool
    placement: bool


class Capabilities(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    service: Literal["slice-manager"]
    api_version: Literal["v1"]
    phase: Literal["bootstrap"]
    features: Features


ERROR_RESPONSES = {
    502: {"description": "Respuesta inválida o error del Slice Manager"},
    503: {"description": "Slice Manager no disponible"},
    504: {"description": "Slice Manager excedió el tiempo límite"},
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    url = os.getenv("SLICE_MANAGER_URL", "http://127.0.0.1:8001").rstrip("/")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment
            or parts.path not in {"", "/"}):
        raise ValueError("SLICE_MANAGER_URL debe ser un origen HTTP(S) sin credenciales ni ruta")
    timeout = float(os.getenv("UPSTREAM_TIMEOUT_SECONDS", "3"))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("UPSTREAM_TIMEOUT_SECONDS debe ser positivo y finito")
    iam_url = os.getenv("IAM_URL", "http://127.0.0.1:8002").rstrip("/")
    iam_parts = urlsplit(iam_url)
    if (iam_parts.scheme not in {"http", "https"} or not iam_parts.hostname
            or iam_parts.username or iam_parts.password or iam_parts.query or iam_parts.fragment
            or iam_parts.path not in {"", "/"}):
        raise ValueError("IAM_URL must be an HTTP(S) origin")
    async with httpx.AsyncClient(
        base_url=url, timeout=httpx.Timeout(timeout), trust_env=False,
        follow_redirects=False,
    ) as client:
        app.state.slice_manager = client
        async with httpx.AsyncClient(base_url=iam_url, timeout=timeout, trust_env=False,
                                     follow_redirects=False) as iam:
            app.state.iam = iam
            # Topology Manager (paso 6): opcional; sin él, sus rutas responden 503.
            topo_url = os.getenv("TOPOLOGY_MANAGER_URL")
            if topo_url:
                topo_url = topo_url.rstrip("/")
                tp = urlsplit(topo_url)
                if (tp.scheme not in {"http", "https"} or not tp.hostname or tp.username or tp.password
                        or tp.query or tp.fragment or tp.path not in {"", "/"}):
                    raise ValueError("TOPOLOGY_MANAGER_URL must be an HTTP(S) origin")
            image_url = os.getenv("IMAGE_CATALOG_URL")
            if image_url:
                image_url = image_url.rstrip("/")
                ip = urlsplit(image_url)
                if (ip.scheme not in {"http", "https"} or not ip.hostname or ip.username or ip.password
                        or ip.query or ip.fragment or ip.path not in {"", "/"}):
                    raise ValueError("IMAGE_CATALOG_URL must be an HTTP(S) origin")
            monitoring_url = os.getenv("MONITORING_URL")
            if monitoring_url:
                monitoring_url = monitoring_url.rstrip("/")
                mp = urlsplit(monitoring_url)
                if (mp.scheme not in {"http", "https"} or not mp.hostname or mp.username or mp.password
                        or mp.query or mp.fragment or mp.path not in {"", "/"}):
                    raise ValueError("MONITORING_URL must be an HTTP(S) origin")
            async with httpx.AsyncClient(base_url=topo_url or "http://topology.invalid", timeout=timeout,
                                         trust_env=False, follow_redirects=False) as topology, \
                    httpx.AsyncClient(base_url=image_url or "http://images.invalid", timeout=timeout,
                                      trust_env=False, follow_redirects=False) as images, \
                    httpx.AsyncClient(base_url=monitoring_url or "http://monitoring.invalid", timeout=timeout,
                                      trust_env=False, follow_redirects=False) as monitoring:
                app.state.topology_manager = topology if topo_url else None
                app.state.image_catalog = images if image_url else None
                app.state.monitoring = monitoring if monitoring_url else None
                yield


app = FastAPI(
    title="G5 API Gateway", version="0.2.0", lifespan=lifespan,
    description="Gateway con autenticación y autorización delegadas a IAM.",
)


async def fetch(request: Request, path: str, model: type[BaseModel], access_token=None) -> BaseModel:
    try:
        response = await request.app.state.slice_manager.get(path, headers={"Authorization": "Bearer " + access_token} if access_token else {})
        if response.status_code in (401, 403):
            raise HTTPException(response.status_code, "not_authorized",
                                headers={"WWW-Authenticate": "Bearer"} if response.status_code == 401 else {})
        if response.status_code == 503:
            raise HTTPException(503, "slice_manager_unavailable")
        if response.status_code != 200:
            logger.warning("slice_manager returned status=%s", response.status_code)
            raise HTTPException(502, "slice_manager_bad_response")
        return model.model_validate(response.json())
    except httpx.TimeoutException:
        raise HTTPException(504, "slice_manager_timeout") from None
    except httpx.RequestError:
        raise HTTPException(503, "slice_manager_unavailable") from None
    except (ValueError, ValidationError):
        raise HTTPException(502, "slice_manager_bad_response") from None


@app.get("/healthz", response_model=Health, tags=["health"])
def health() -> Health:
    # Process liveness does not claim dependency readiness.
    return Health()


@app.get("/readyz", response_model=Readiness, tags=["health"], responses=ERROR_RESPONSES)
async def ready(request: Request) -> Readiness:
    await fetch(request, "/readyz", UpstreamHealth)
    iam_health = await iam_call(request, "GET", "/readyz")
    if iam_health != {"service": "iam", "status": "ok"}:
        raise HTTPException(502, "iam_bad_response")
    return Readiness(dependencies={"slice-manager": "ok", "iam": "ok"})


@app.get("/v1/platform/capabilities", response_model=Capabilities,
         tags=["platform"], responses=ERROR_RESPONSES)
async def capabilities(request: Request, access_token=Depends(platform_access)) -> BaseModel:
    return await fetch(request, "/v1/capabilities", Capabilities, access_token)


app.include_router(router)


# --- Slices (D-12): rutas explícitas hacia el Slice Manager; la autorización la decide él con IAM.
SliceId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=64,
                                       pattern=r"^[A-Za-z0-9_-]+$")]
SLICE_STATUSES = {200, 202, 401, 403, 404, 409, 413, 422, 502, 503, 504}


class SliceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    spec: dict[str, Any]
    zone: str | None = Field(default=None, max_length=64)
    guest: dict[str, Any] | None = Field(default=None, description="Acceso a VMs Ubuntu; lo valida el slice-manager")


class PlacementPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    spec: dict[str, Any]
    zone: str | None = Field(default=None, max_length=64)


class SliceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any]
    zone: str | None = Field(default=None, max_length=64)


async def upstream_call(client, name: str, method: str, path: str, access_token: str, body=None, key=None):
    """Reenvío explícito a un servicio interno: token del usuario, cuerpo JSON y errores con detalle legible."""
    if client is None:
        raise HTTPException(503, name + "_unavailable")
    headers = {"Authorization": "Bearer " + access_token}
    if key:
        headers["Idempotency-Key"] = key
    timeout = float(os.getenv("SLICE_TIMEOUT_SECONDS", "30"))
    try:
        response = await client.request(method, path, headers=headers, json=body, timeout=timeout)
    except httpx.TimeoutException:
        raise HTTPException(504, name + "_timeout") from None
    except httpx.RequestError:
        raise HTTPException(503, name + "_unavailable") from None
    if response.status_code not in SLICE_STATUSES | {201, 204}:
        logger.warning("%s returned status=%s", name, response.status_code)
        raise HTTPException(502, name + "_bad_response")
    if response.status_code == 204:
        return Response(status_code=204)
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, name + "_bad_response") from None
    if response.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        headers = {"WWW-Authenticate": "Bearer"} if response.status_code == 401 else {}
        if isinstance(detail, list):  # 422 de validación: solo campo y mensaje (nunca el valor enviado)
            parts = ["%s: %s" % (".".join(str(x) for x in e.get("loc", []) if x != "body"), e.get("msg", ""))
                     for e in detail[:5] if isinstance(e, dict)]
            detail = "; ".join(parts)[:500] or None
        raise HTTPException(response.status_code, detail if isinstance(detail, str) else name + "_error",
                            headers=headers)
    return JSONResponse(status_code=response.status_code, content=data)


async def slice_call(request: Request, method: str, path: str, access_token: str, body=None, key=None):
    return await upstream_call(request.app.state.slice_manager, "slice_manager", method, path, access_token, body, key)


async def topology_call(request: Request, method: str, path: str, access_token: str, body=None):
    return await upstream_call(request.app.state.topology_manager, "topology_manager", method, path, access_token, body)


@app.post("/v1/slices", status_code=202, tags=["slices"], responses=ERROR_RESPONSES)
async def create_slice(body: SliceCreate, request: Request, key: IdempotencyKey, access_token=Depends(token)):
    return await slice_call(request, "POST", "/v1/slices", access_token, body.model_dump(exclude_none=True), key)


@app.post("/v1/placements/preview", tags=["placement"], responses=ERROR_RESPONSES,
          description="Vista previa del VM Placement: dónde quedaría cada VM ahora, sin reservar ni desplegar.")
async def placement_preview(body: PlacementPreview, request: Request, access_token=Depends(token)):
    return await slice_call(request, "POST", "/v1/placements/preview", access_token, body.model_dump(exclude_none=True))


@app.get("/v1/slices", tags=["slices"], responses=ERROR_RESPONSES)
async def list_slices(request: Request, access_token=Depends(token)):
    return await slice_call(request, "GET", "/v1/slices", access_token)


@app.get("/v1/slices/{slice_id}", tags=["slices"], responses=ERROR_RESPONSES)
async def get_slice(slice_id: SliceId, request: Request, access_token=Depends(token)):
    return await slice_call(request, "GET", "/v1/slices/" + slice_id, access_token)


@app.put("/v1/slices/{slice_id}", status_code=202, tags=["slices"], responses=ERROR_RESPONSES)
async def update_slice(slice_id: SliceId, body: SliceUpdate, request: Request, key: IdempotencyKey,
                       access_token=Depends(token)):
    return await slice_call(request, "PUT", "/v1/slices/" + slice_id, access_token, body.model_dump(exclude_none=True), key)


@app.delete("/v1/slices/{slice_id}", status_code=202, tags=["slices"], responses=ERROR_RESPONSES)
async def delete_slice(slice_id: SliceId, request: Request, key: IdempotencyKey, access_token=Depends(token)):
    return await slice_call(request, "DELETE", "/v1/slices/" + slice_id, access_token, key=key)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(e["loc"]), "type": e["type"], "msg": e["msg"]} for e in exc.errors()
    ]})


MAX_JSON_BYTES = int(os.getenv("GATEWAY_MAX_JSON_BYTES", str(1024 * 1024)))


@app.middleware("http")
async def limite_de_cuerpo(request, call_next):
    """Rechaza en la entrada los cuerpos JSON gigantes (413). Antes llegaban hasta el platform-manager, que cortaba la
    conexión, y el usuario veía un 503 «servicio no disponible». La importación de imágenes tiene su propio límite."""
    if request.method in ("POST", "PUT", "PATCH") and not request.url.path.startswith("/v1/images"):
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Content-Length inválido"})
        if length > MAX_JSON_BYTES:
            return JSONResponse(status_code=413, content={
                "detail": "Cuerpo demasiado grande: %d bytes (máximo %d)" % (length, MAX_JSON_BYTES)})
    return await call_next(request)


@app.middleware("http")
async def no_cache(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


# --- Observabilidad: método RED (Rate, Errors, Duration) por ruta para Prometheus. La ruta es la plantilla
# (/v1/slices/{slice_id}), nunca la URL concreta, para no disparar la cardinalidad ni filtrar identificadores.
LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
REQUESTS = {}     # (method, route, status) -> n
LATENCY = {}      # (method, route) -> [buckets..., +Inf, sum]
ZERO_STATUSES = ("401", "500", "502", "503", "504")   # códigos que miran las alertas


@app.middleware("http")
async def red_metrics(request, call_next):
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        route = getattr(request.scope.get("route"), "path", None) or "otra"
        if route != "/metrics":
            elapsed = time.perf_counter() - start
            key = (request.method, route, str(status))
            REQUESTS[key] = REQUESTS.get(key, 0) + 1
            h = LATENCY.setdefault((request.method, route), [0] * (len(LATENCY_BUCKETS) + 1) + [0.0])
            for i, b in enumerate(LATENCY_BUCKETS):
                if elapsed <= b:
                    h[i] += 1
            h[len(LATENCY_BUCKETS)] += 1
            h[-1] += elapsed


@app.get("/metrics", response_class=PlainTextResponse, tags=["observabilidad"],
         summary="Métricas Prometheus del gateway (solo red interna; nginx no la publica)")
def metrics():
    lines = ["# HELP g5_http_requests_total Peticiones atendidas por el gateway por método, ruta y código",
             "# TYPE g5_http_requests_total counter"]
    # Las series de 401 y 5xx de cada ruta de la API existen en 0 desde el arranque: las alertas usan increase(),
    # que no ve el salto de una serie que nace con su primer valor (25 tokens falsos seguidos daban 0).
    counts = {(m, r.path, c): 0 for r in app.routes if getattr(r, "path", "").startswith("/v1/")
              for m in sorted(getattr(r, "methods", None) or ()) if m != "HEAD" for c in ZERO_STATUSES}
    counts.update(REQUESTS)
    lines += ['g5_http_requests_total{method="%s",route="%s",status="%s"} %d' % (m, r, c, n)
              for (m, r, c), n in sorted(counts.items())]
    lines += ["# HELP g5_http_request_duration_seconds Latencia de las peticiones del gateway",
              "# TYPE g5_http_request_duration_seconds histogram"]
    for (m, r), h in sorted(dict(LATENCY).items()):
        labels = 'method="%s",route="%s"' % (m, r)
        for b, n in zip(LATENCY_BUCKETS, h):
            lines.append('g5_http_request_duration_seconds_bucket{%s,le="%s"} %d' % (labels, b, n))
        lines.append('g5_http_request_duration_seconds_bucket{%s,le="+Inf"} %d' % (labels, h[len(LATENCY_BUCKETS)]))
        lines.append('g5_http_request_duration_seconds_sum{%s} %.6f' % (labels, h[-1]))
        lines.append('g5_http_request_duration_seconds_count{%s} %d' % (labels, h[len(LATENCY_BUCKETS)]))
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")



VmName = Annotated[str, PathParam(pattern=r"^[a-z][a-z0-9-]{0,31}$")]


@app.post("/v1/slices/{slice_id}/vms/{vm}/console", tags=["slices"], responses=ERROR_RESPONSES)
async def vm_console(slice_id: SliceId, vm: VmName, request: Request, access_token=Depends(token)):
    return await slice_call(request, "POST", "/v1/slices/%s/vms/%s/console" % (slice_id, vm), access_token)


UserId = Annotated[str, PathParam(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class AssignmentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")


@app.get("/v1/slices/{slice_id}/assignments", tags=["slices"], responses=ERROR_RESPONSES)
async def slice_assignments(slice_id: SliceId, request: Request, access_token=Depends(token)):
    return await slice_call(request, "GET", f"/v1/slices/{slice_id}/assignments", access_token)


@app.post("/v1/slices/{slice_id}/assignments", tags=["slices"], responses=ERROR_RESPONSES)
async def assign_slice(slice_id: SliceId, body: AssignmentBody, request: Request, access_token=Depends(token)):
    return await slice_call(request, "POST", f"/v1/slices/{slice_id}/assignments", access_token, body.model_dump())


@app.delete("/v1/slices/{slice_id}/assignments/{user_id}", tags=["slices"], responses=ERROR_RESPONSES)
async def unassign_slice(slice_id: SliceId, user_id: UserId, request: Request, access_token=Depends(token)):
    return await slice_call(request, "DELETE", f"/v1/slices/{slice_id}/assignments/{user_id}", access_token)

# --- Topologías y borradores (paso 6): rutas explícitas hacia el Topology Manager, dueño del documento.
DraftId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
JsonBody = Annotated[dict[str, Any], Body()]


@app.get("/v1/topologies/catalog", tags=["topologies"], responses=ERROR_RESPONSES)
async def topology_catalog(request: Request, access_token=Depends(token)):
    return await topology_call(request, "GET", "/v1/topologies/catalog", access_token)


@app.post("/v1/topologies/{operation}", tags=["topologies"], responses=ERROR_RESPONSES)
async def topology_operation(operation: Literal["generate", "combine", "validate", "compile"], body: JsonBody,
                             request: Request, access_token=Depends(token)):
    return await topology_call(request, "POST", "/v1/topologies/" + operation, access_token, body)


@app.get("/v1/drafts", tags=["drafts"], responses=ERROR_RESPONSES)
async def list_drafts(request: Request, access_token=Depends(token)):
    return await topology_call(request, "GET", "/v1/drafts", access_token)


@app.post("/v1/drafts", status_code=201, tags=["drafts"], responses=ERROR_RESPONSES)
async def create_draft(body: JsonBody, request: Request, access_token=Depends(token)):
    return await topology_call(request, "POST", "/v1/drafts", access_token, body)


@app.get("/v1/drafts/{draft_id}", tags=["drafts"], responses=ERROR_RESPONSES)
async def get_draft(draft_id: DraftId, request: Request, access_token=Depends(token)):
    return await topology_call(request, "GET", "/v1/drafts/" + draft_id, access_token)


@app.put("/v1/drafts/{draft_id}", tags=["drafts"], responses=ERROR_RESPONSES)
async def update_draft(draft_id: DraftId, body: JsonBody, request: Request, access_token=Depends(token)):
    return await topology_call(request, "PUT", "/v1/drafts/" + draft_id, access_token, body)


@app.delete("/v1/drafts/{draft_id}", tags=["drafts"], responses=ERROR_RESPONSES)
async def delete_draft(draft_id: DraftId, request: Request, access_token=Depends(token)):
    return await topology_call(request, "DELETE", "/v1/drafts/" + draft_id, access_token)



# --- Monitoreo (D-13): estado actual e historial de los servidores; lectura para usuarios autenticados.
@app.get("/v1/monitoring/state", tags=["monitoring"], responses=ERROR_RESPONSES)
async def monitoring_state(request: Request, provider: Literal["linux", "openstack"] | None = None,
                           access_token=Depends(token)):
    path = "/v1/monitoring/state" + ("?provider=" + provider if provider else "")
    return await upstream_call(request.app.state.monitoring, "monitoring", "GET", path, access_token)


@app.get("/v1/monitoring/history", tags=["monitoring"], responses=ERROR_RESPONSES)
async def monitoring_history(request: Request,
                             host: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")],
                             minutes: Annotated[int, Query(ge=1, le=1440)] = 60, access_token=Depends(token)):
    return await upstream_call(request.app.state.monitoring, "monitoring", "GET",
                               "/v1/monitoring/history?host=%s&minutes=%d" % (host, minutes), access_token)


@app.get("/v1/alerts", tags=["monitoring"], responses=ERROR_RESPONSES,
         summary="Alertas de Alertmanager (activas o historial); solo administrador")
async def alerts(request: Request, state: Literal["active", "all"] = "active", access_token=Depends(token)):
    return await upstream_call(request.app.state.monitoring, "monitoring", "GET", "/v1/alerts?state=" + state,
                               access_token)


# --- Imágenes (D-15): rutas explícitas hacia el Image Catalog. La importación se reenvía en streaming.
@app.get("/v1/images", tags=["images"], responses=ERROR_RESPONSES)
async def list_images(request: Request, access_token=Depends(token)):
    return await upstream_call(request.app.state.image_catalog, "image_catalog", "GET", "/v1/images", access_token)


@app.post("/v1/images", status_code=201, tags=["images"], responses=ERROR_RESPONSES)
async def import_image(request: Request, name: str, disk_format: Literal["qcow2", "raw"] = "qcow2",
                       description: str = "", access_token=Depends(token)):
    client = request.app.state.image_catalog
    if client is None:
        raise HTTPException(503, "image_catalog_unavailable")
    length = request.headers.get("content-length")
    if not length or not length.isdigit():
        raise HTTPException(411, "Se requiere Content-Length")

    async def body():
        async for chunk in request.stream():
            yield chunk

    try:
        response = await client.post("/v1/images", params={"name": name, "disk_format": disk_format, "description": description},
                                     content=body(), headers={"Authorization": "Bearer " + access_token,
                                                              "Content-Length": length,
                                                              "Content-Type": "application/octet-stream"},
                                     timeout=httpx.Timeout(900, connect=10))
    except httpx.TimeoutException:
        raise HTTPException(504, "image_catalog_timeout") from None
    except httpx.RequestError:
        raise HTTPException(503, "image_catalog_unavailable") from None
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, "image_catalog_bad_response") from None
    if response.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        raise HTTPException(response.status_code if response.status_code in SLICE_STATUSES | {411} else 502,
                            detail if isinstance(detail, str) else "image_catalog_error",
                            headers={"WWW-Authenticate": "Bearer"} if response.status_code == 401 else {})
    return JSONResponse(status_code=response.status_code, content=data)

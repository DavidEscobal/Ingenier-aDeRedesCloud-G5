"""API REST del Driver Linux, sin dependencias Python externas en el headnode."""
import argparse
import fcntl
import hashlib
import hmac
import json
import os
import re
import socket
import socketserver
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from .agent import inspect_image
from .backend import SSHBackend, MemoryBackend, RemoteError
from .console import Consoles
from .domain import provider_of
from .drivers import default_drivers
from .drivers.linux_adapter import adapt, needs_adapter
from .drivers.openstack.session import load_env_file
from .engine import Engine
from .model import Fault, require, validate, digest, fields, canonical
from .store import Store


class Application:
    def __init__(self, config, state, keys, simulate=False, backend=None):
        self.config = config
        self.backend = backend or (MemoryBackend(config) if simulate else SSHBackend(config))
        self.store = Store(state, config, default_drivers(config, self.backend))
        self.engine = Engine(self.store, self.backend)
        self.consoles = Consoles(self.store, self.backend)
        self.keys = keys
        self.image_lock = threading.RLock()
        # Copias de Glance al almacén Linux en curso: nombre -> estado (una sola descarga por nombre).
        self.pulls, self.pulls_lock = {}, threading.Lock()
        (self.store.directory / 'images').mkdir(exist_ok=True)

    def identity(self, bearer):
        require(bearer.startswith('Bearer '), 'Bearer token requerido', 401)
        h = hashlib.sha256(bearer[7:].encode()).hexdigest()
        for key in self.keys:
            if hmac.compare_digest(key['sha256'], h):
                return key['subject'], key['role'] in ('admin', 'service')
        raise Fault('Token inválido', 401)

    def nodes(self):
        result = []
        for name in sorted(self.backend.nodes):
            try:
                report = self.backend.call(name, 'doctor')
            except Exception as exc:
                report = {'ok': False, 'error': str(exc), 'node': name}
            if name in self.config['workers']:
                rows = self.store.rows('SELECT enabled FROM nodes WHERE id=?', (name,))
                report['enabled'] = bool(rows[0]['enabled'])
                report['capacity'] = self.config['workers'][name]['capacity']
                report['allocated'] = self.store.rows('SELECT COALESCE(SUM(cpu),0) AS vcpus, COALESCE(SUM(mem),0) AS memory_mb, COALESCE(SUM(disk),0) AS disk_gb FROM allocations WHERE worker=?', (name,))[0]
            result.append(report)
        return result

    # Eventos del historial que se cuentan para el monitoreo (contadores monótonos para Prometheus).
    OBSERVED_EVENTS = ('ACCEPTED', 'READY', 'DELETED', 'FAILED', 'FAILED_CLEANED', 'RETRY', 'ERROR')

    def platform_summary(self):
        """Estado de la plataforma para la observabilidad: slices por proveedor y estado, trabajos activos (y el
        más antiguo, para detectar despliegues atascados) y totales de eventos del historial."""
        s, now = self.store, time.time()
        slices = s.rows('SELECT provider, status, COUNT(*) AS n FROM slices GROUP BY provider, status')
        active = s.rows("SELECT COUNT(*) AS n, MIN(created) AS oldest FROM jobs "
                        "WHERE status NOT IN ('SUCCEEDED','FAILED')")[0]
        marks = ','.join('?' * len(self.OBSERVED_EVENTS))
        events = s.rows('SELECT event, COUNT(*) AS n FROM events WHERE event IN (%s) GROUP BY event' % marks,
                        self.OBSERVED_EVENTS)
        return {'slices': slices, 'jobs_active': active['n'],
                'oldest_active_job_s': round(now - active['oldest'], 1) if active['oldest'] else 0,
                'events': {e: 0 for e in self.OBSERVED_EVENTS} | {r['event']: r['n'] for r in events}}

    def metrics(self):
        """Una muestra de telemetría para el servicio de monitoreo: workers Linux (agente, en paralelo) con su
        capacidad y lo reservado por G5, y los hipervisores de OpenStack según Nova. Un fallo por nodo no
        tumba la respuesta: se informa en `error`."""
        def linux(name):
            row = {'node': name, 'zone': self.config['workers'][name].get('zone', 'linux'),
                   'capacity': self.config['workers'][name]['capacity']}
            rows = self.store.rows('SELECT enabled FROM nodes WHERE id=?', (name,))
            row['enabled'] = bool(rows[0]['enabled']) if rows else False
            row['allocated'] = self.store.rows('SELECT COUNT(*) AS vms, COALESCE(SUM(cpu),0) AS vcpus, COALESCE(SUM(mem),0) AS memory_mb, '
                                               'COALESCE(SUM(disk),0) AS disk_gb FROM allocations WHERE worker=?', (name,))[0]
            try:
                row['metrics'] = self.backend.call(name, 'metrics', interval=1.0)
            except Exception as exc:
                row['error'] = str(exc)[:300]
            return row
        workers = sorted(self.config['workers'])
        results = [None] * len(workers)
        threads = [threading.Thread(target=lambda i=i, n=n: results.__setitem__(i, linux(n))) for i, n in enumerate(workers)]
        for t in threads: t.start()
        for t in threads: t.join()
        out = {'timestamp': time.time(), 'linux': results, 'openstack': None, 'platform': self.platform_summary()}
        if 'openstack' in self.store.drivers and 'openstack' in self.config:
            try:
                out['openstack'] = {'hosts': self.store.drivers['openstack'].hypervisors()}
            except Exception as exc:
                out['openstack'] = {'hosts': [], 'error': str(exc)[:300]}
        return out

    def route(self, method, path, body, owner, admin, key):
        s = self.store
        if method == 'GET' and path == '/v1/capabilities':
            return 200, {'driver': 'linux', 'version': '2.1.0', 'simulated': self.backend.simulated,
                         'network': ['802.1ad-qinq'], 'images': ['qcow2'], 'console': 'novnc-token',
                         'topologies': ['ex1', 'lineal', 'anillo'], 'disk_unit': self.config.get('disk_unit', 'GiB'),
                         'lifecycle': ['create', 'inspect', 'start', 'stop', 'delete', 'reconcile'], 'live_migration': False,
                         'providers': {name: driver.capabilities() for name, driver in s.drivers.items()
                                       if name != 'openstack' or 'openstack' in self.config}}
        if method == 'GET' and path == '/v1/nodes':
            require(admin, 'Requiere rol admin/service', 403)
            return 200, self.nodes()
        if method == 'GET' and path == '/v1/metrics':
            require(admin, 'Requiere rol admin/service', 403)
            return 200, self.metrics()
        match = re.fullmatch(r'/v1/nodes/([a-z][a-z0-9-]{0,31})', path)
        if method == 'PATCH' and match:
            require(admin, 'Requiere rol admin/service', 403)
            name = match.group(1)
            require(name in self.config['workers'], 'Worker inexistente', 404)
            fields(body, ('enabled',), ('enabled',))
            require(type(body['enabled']) is bool, 'enabled debe ser booleano')
            with s.tx() as db:
                db.execute('UPDATE nodes SET enabled=? WHERE id=?', (int(body['enabled']), name))
            return 200, {'node': name, 'enabled': body['enabled']}
        if path == '/v1/provider-images/openstack' and method == 'GET':
            require('openstack' in s.drivers and 'openstack' in self.config, 'OpenStack no configurado', 409)
            return 200, s.drivers['openstack'].list_images()
        if path == '/v1/images' and method == 'GET':
            return 200, s.rows('SELECT * FROM images ORDER BY created')
        match = re.fullmatch(r'/v1/images/([0-9a-f]{64})', path)
        if match and method == 'DELETE':
            require(admin, 'Requiere rol admin/service', 403)
            image = match.group(1)
            with self.image_lock:
                with s.tx() as db:
                    require(not db.execute('SELECT 1 FROM allocations WHERE image=?', (image,)).fetchone(), 'Imagen referenciada por VM o reserva', 409)
                    require(db.execute('SELECT 1 FROM images WHERE id=?', (image,)).fetchone(), 'Imagen inexistente', 404)
                    # Retirar primero el catálogo; archivo huérfano si hay corte es inocuo/reimportable.
                    db.execute('DELETE FROM images WHERE id=?', (image,))
                image_file = s.directory / 'images' / (image + '.qcow2')
                if image_file.exists():
                    image_file.unlink()
            return 200, {'deleted': image, 'worker_copies': 'GC independiente; se preservan bases en uso'}
        match = re.fullmatch(r'/v1/nodes/([a-z][a-z0-9-]{0,31})/cache/gc', path)
        if match and method == 'POST':
            require(admin, 'Requiere rol admin/service', 403)
            node = match.group(1)
            require(node in self.config['workers'], 'Worker inexistente', 404)
            fields(body, ('all_unused',))
            require(type(body.get('all_unused', False)) is bool, 'all_unused debe ser booleano')
            return 200, self.backend.call(node, 'cache_gc', all_unused=body.get('all_unused', False))
        if path == '/v1/slices':
            if method == 'GET':
                return 200, s.rows('SELECT id,owner,name,provider,status,reserved FROM slices' + ('' if admin else ' WHERE owner=?'), () if admin else (owner,))
            if method == 'POST':
                if needs_adapter(body):
                    if self.config.get('require_central_fabric'):
                        require(all(isinstance(v, dict) and v.get('host') for v in body['vms']),
                                'Falta el servidor asignado por VM Placement en el clúster Linux', 409)
                    workers = [r['id'] for r in s.rows('SELECT id FROM nodes WHERE enabled=1 ORDER BY id')
                               if r['id'] in self.config.get('workers', {})]
                    body = adapt(body, workers, self.linux_image_ready)
                spec = validate(body, self.config)
                # La misma petición ya aceptada conserva respuesta incluso si un nodo cayó después.
                with s.tx() as db:
                    existing = s._existing(db, owner, key, {'action': 'create', 'spec': spec})
                if existing:
                    return 202, existing
                s.drivers[provider_of(spec)].preflight(spec)
                with self.image_lock:
                    job = s.create(owner, key, spec)
                s.event(job['slice_id'], job['id'], 'ACCEPTED', owner)
                return 202, job
        match = re.fullmatch(r'/v1/operations/([0-9a-f]{32})', path)
        if match and method == 'GET':
            rows = s.rows('SELECT * FROM jobs WHERE id=?', (match.group(1),))
            require(rows and (admin or rows[0]['owner'] == owner), 'Operación inexistente', 404)
            return 200, rows[0]
        match = re.fullmatch(r'/v1/slices/([0-9a-f]{32})(?:/(events|diagnostics|reconcile|start|stop))?', path)
        if match:
            sid, sub = match.groups()
            row = s.get_slice(sid, owner, admin)
            if method == 'GET' and not sub:
                return 200, self.with_image_names(row)
            if method == 'DELETE' and not sub:
                return 202, s.mutate(sid, owner, admin, key, 'delete')
            if method == 'PUT' and not sub:   # editar un slice desplegado (R1B-I-13)
                require(not needs_adapter(body), 'Editar slices desplegados aún no está disponible en Linux', 409)
                spec = validate(body, self.config)
                s.drivers[provider_of(spec)].preflight(spec)
                job = s.update(sid, owner, admin, key, spec)
                s.event(sid, job['id'], 'ACCEPTED', owner + ' (edición)')
                return 202, job
            if method == 'POST' and sub in ('reconcile', 'start', 'stop'):
                fields(body, ())
                return 202, s.mutate(sid, owner, admin, key, sub)
            if method == 'GET' and sub == 'events':
                return 200, s.rows('SELECT * FROM events WHERE slice_id=? ORDER BY seq DESC LIMIT 1000', (sid,))
            if method == 'GET' and sub == 'diagnostics':
                return 200, dict(s.drivers[row['provider']].inspect(row['plan'], s), slice_id=sid, provider=row['provider'])
        match = re.fullmatch(r'/v1/slices/([0-9a-f]{32})/vms/([a-z][a-z0-9-]{0,31})/console', path)
        if match and method == 'POST':
            fields(body, ('ttl',))
            row = s.get_slice(match.group(1), owner, admin)
            if row['provider'] == 'linux':
                return 201, self.consoles.issue(match.group(1), match.group(2), owner, admin, body.get('ttl', 120))
            require(row['status'] == 'READY', 'Slice no disponible', 409)
            s.event(row['id'], None, 'CONSOLE', owner + '/' + match.group(2))
            return 201, s.drivers[row['provider']].console(s, row['id'], match.group(2))
        match = re.fullmatch(r'/v1/slices/([0-9a-f]{32})/vms/([a-z][a-z0-9-]{0,31})/probe', path)
        if match and method == 'POST':
            fields(body, ('kind', 'target', 'packet_bytes'))
            row = s.get_slice(match.group(1), owner, admin)
            require(row['provider'] == 'linux', 'Sondeo serie disponible solo en el driver Linux', 409)
            require(row['status'] == 'READY', 'Slice no disponible', 409)
            require(not self.backend.simulated, 'Sondeo requiere hardware real', 409)
            vm = next((v for v in row['plan']['vms'] if v['name'] == match.group(2)), None)
            require(vm, 'VM inexistente', 404)
            return 200, self.backend.call(vm['worker'], 'guest_probe', sid=row['id'], vm_name=vm['name'], **body)
        raise Fault('Ruta o método inexistente', 404)

    def with_image_names(self, row):
        """En Linux la spec guarda la imagen por su SHA-256 (así la identifica el agente). Para mostrarla se agrega
        `image_name` con el nombre del catálogo; la spec almacenada no cambia."""
        vms = [v for v in (row.get('spec') or {}).get('vms') or [] if isinstance(v, dict)]
        ids = sorted({v['image'] for v in vms if re.fullmatch(r'[0-9a-f]{64}', str(v.get('image', '')))})
        if ids:
            found = self.store.rows('SELECT id, name FROM images WHERE id IN (%s)' % ','.join('?' * len(ids)), tuple(ids))
            names = {r['id']: r['name'] for r in found}
            for v in vms:
                if v.get('image') in names:
                    v['image_name'] = names[v['image']]
        return row

    def cached_linux_image(self, name):
        row = self.store.rows('SELECT id FROM images WHERE name=? ORDER BY created DESC', (name,))
        if row and (self.store.directory / 'images' / (row[0]['id'] + '.qcow2')).exists():
            return row[0]['id']
        return None

    def linux_image(self, name, progress=None):
        """Copia local (almacén Linux) de una imagen del catálogo, traída de Glance si falta. Devuelve su SHA-256.

        La descarga (minutos para una Ubuntu de 1,5 GB) va fuera de `image_lock`: solo el alta final lo toma, así que
        crear o borrar slices no espera a una copia en curso."""
        cached = self.cached_linux_image(name)
        if cached:
            return cached
        require('openstack' in self.store.drivers and 'openstack' in self.config,
                'Imagen %s ausente del almacén Linux y sin Glance para traerla' % name, 409)
        limit = self.config['max_image_gb'] * 1024**3
        tmp = self.store.directory / 'images' / ('pull-' + os.urandom(8).hex() + '.part')
        h = hashlib.sha256()
        try:
            with tmp.open('wb') as target:
                def sink(chunk):
                    target.write(chunk); h.update(chunk)
                    if progress is not None:
                        progress['bytes'] = progress.get('bytes', 0) + len(chunk)
                got = self.store.drivers['openstack'].download_image(name, sink, limit)
                target.flush(); os.fsync(target.fileno())
            require(got['size'] > 0, 'Imagen vacía en Glance', 502)
            image = h.hexdigest()
            info = inspect_image(tmp)
            path = self.store.directory / 'images' / (image + '.qcow2')
            with self.image_lock:
                os.chmod(str(tmp), 0o444)
                os.replace(str(tmp), str(path))
                with self.store.tx() as db:
                    db.execute('INSERT OR IGNORE INTO images VALUES(?,?,?,?,?)', (image, name, got['size'], info['virtual-size'], time.time()))
            return image
        finally:
            if tmp.exists():
                tmp.unlink()

    def prefetch_linux_image(self, name):
        """Inicia (una sola vez por nombre) la copia de Glance al almacén Linux en segundo plano; devuelve su estado."""
        with self.pulls_lock:
            state = self.pulls.get(name)
            if state and state['status'] == 'PULLING':
                return state
            state = self.pulls[name] = {'status': 'PULLING', 'bytes': 0, 'started': time.time()}

        def run():
            try:
                self.linux_image(name, state)
                state['status'] = 'READY'
            except Exception as exc:  # el error se informa en el siguiente intento de crear el slice
                state.update(status='FAILED', error=str(exc)[:300])
        threading.Thread(target=run, name='pull-' + name, daemon=True).start()
        return state

    def linux_image_ready(self, name):
        """Para el adaptador Linux: SHA-256 si la imagen ya está en el almacén; si no, la precarga y rechaza con 409."""
        cached = self.cached_linux_image(name)
        if cached:
            return cached
        previous = self.pulls.get(name)
        if previous and previous['status'] == 'FAILED':
            error = previous.get('error', '')
            self.prefetch_linux_image(name)  # reintento
            raise Fault('No se pudo copiar %s al clúster Linux (%s); se reintenta la copia, pruebe de nuevo en unos minutos'
                        % (name, error), 409)
        state = self.prefetch_linux_image(name)
        raise Fault('La imagen %s se está copiando al clúster Linux desde Glance (%d MB copiados); '
                    'vuelva a desplegar en unos minutos' % (name, state.get('bytes', 0) // 1024**2), 409)

    def upload(self, image, name, size, stream):
        digest(image)
        require(0 < size <= self.config['max_image_gb'] * 1024**3, 'Tamaño de imagen fuera del límite', 413)
        require(isinstance(name, str) and 1 <= len(name) <= 100, 'X-Image-Name requerido')
        path = self.store.directory / 'images' / (image + '.qcow2')
        with self.image_lock:
            tmp = path.with_suffix('.part')
            try:
                h, remaining = hashlib.sha256(), size
                with tmp.open('wb') as target:
                    while remaining:
                        data = stream.read(min(1024 * 1024, remaining))
                        require(data, 'Subida incompleta')
                        target.write(data); h.update(data); remaining -= len(data)
                    target.flush(); os.fsync(target.fileno())
                require(h.hexdigest() == image, 'Checksum SHA256 incorrecto')
                require(not self.backend.simulated, 'Importe una imagen de prueba con la CLI seed-demo en modo simulado', 409)
                info = inspect_image(tmp)
                # Nunca sobrescribir una base ya usada con otra estructura.
                os.chmod(str(tmp), 0o444)
                os.replace(str(tmp), str(path))
                with self.store.tx() as db:
                    db.execute('INSERT OR IGNORE INTO images VALUES(?,?,?,?,?)', (image, name, size, info['virtual-size'], time.time()))
                return {'id': image, 'size': size, 'virtual_size': info['virtual-size']}
            finally:
                if tmp.exists():
                    tmp.unlink()

    def close(self):
        self.engine.close(); self.consoles.close()


class Server(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    request_queue_size = 64
    def __init__(self, address, app):
        self.app = app
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            request.close(); return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release(); raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'G5Driver/1.0'

    def log_message(self, fmt, *args):
        # Sin Authorization, query strings ni contenido de tokens.
        print(canonical({'time': time.time(), 'method': self.command, 'path': urlsplit(self.path).path}), flush=True)

    def setup(self):
        super().setup()
        self.connection.settimeout(120)

    def handle_request(self):
        app = self.server.app
        try:
            path = urlsplit(self.path).path
            if self.command == 'GET' and path == '/healthz':
                return self.reply(200, {'ok': True, 'simulated': app.backend.simulated})
            owner, admin = app.identity(self.headers.get('Authorization', ''))
            if self.command == 'GET' and path == '/openapi.json':
                return self.reply(200, json.loads((Path(__file__).parent.parent / 'api' / 'openapi.json').read_text()))
            require(not self.headers.get('Transfer-Encoding'), 'Use Content-Length, no chunked')
            length = int(self.headers.get('Content-Length', '0'))
            require(length >= 0, 'Content-Length inválido')
            provider_image = re.fullmatch(r'/v1/provider-images/openstack/([a-z0-9][a-z0-9._-]{0,62})', path)
            if self.command == 'PUT' and provider_image:
                require(admin, 'Requiere rol admin/service', 403)
                require(not self.headers.get('Transfer-Encoding'), 'Use Content-Length, no chunked')
                require(0 < length <= app.config.get('max_image_gb', 4) * 1024**3, 'Tamaño de imagen fuera del límite', 413)
                require('openstack' in app.store.drivers and 'openstack' in app.config, 'OpenStack no configurado', 409)
                fmt = (parse_qs(urlsplit(self.path).query).get('disk_format') or ['qcow2'])[0]
                imported = app.store.drivers['openstack'].import_image(provider_image.group(1), fmt, length, self.rfile)
                if app.config.get('workers'):  # Linux la tendrá lista al desplegar (sin esperar la descarga)
                    app.prefetch_linux_image(provider_image.group(1))
                return self.reply(201, imported)
            upload = re.fullmatch(r'/v1/images/([0-9a-f]{64})', path)
            if self.command == 'PUT' and upload:
                require(admin, 'Requiere rol admin/service', 403)
                return self.reply(201, app.upload(upload.group(1), self.headers.get('X-Image-Name', ''), length, self.rfile))
            require(length <= 2 * 1024**2, 'JSON demasiado grande', 413)
            raw = self.rfile.read(length) if length else b'{}'
            body = json.loads(raw.decode())
            code, result = app.route(self.command, path, body, owner, admin, self.headers.get('Idempotency-Key', ''))
            self.reply(code, result)
        except Fault as exc:
            self.reply(exc.status, {'error': str(exc)})
        except (ValueError, UnicodeError, TypeError, KeyError) as exc:
            self.reply(400, {'error': 'Petición inválida: ' + str(exc)[:300]})
        except (RemoteError, socket.timeout) as exc:
            self.reply(503, {'error': str(exc)})
        except Exception as exc:
            print('INTERNAL: ' + repr(exc), flush=True)
            self.reply(500, {'error': 'Fallo interno; revisar journal del servicio'})

    def reply(self, code, value):
        data = canonical(value).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    do_GET = handle_request
    do_POST = handle_request
    do_DELETE = handle_request
    do_PATCH = handle_request
    do_PUT = handle_request


LOOPBACK = ('127.0.0.1', '::1', 'localhost')


def bind_allowed(host, cert=None, key=None, internal_network=False):
    """HTTP plano solo en loopback; fuera de él, TLS o una red interna declarada.

    `internal_network` es para el contenedor platform-manager: escucha en 0.0.0.0
    dentro de la red Docker `control`, sin puerto publicado en el host. La
    autenticación Bearer sigue siendo obligatoria.
    """
    return host in LOOPBACK or bool(cert and key) or bool(internal_network)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--config', default='config/cluster.json')
    p.add_argument('--state', default='state')
    p.add_argument('--keys', default='config/keys.json')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8085)
    p.add_argument('--cert'); p.add_argument('--key')
    p.add_argument('--simulate', action='store_true')
    p.add_argument('--require-central-fabric', action='store_true',
                   help='exige circuitos verificados del OVS central para admitir slices nuevos')
    p.add_argument('--openstack-env', default='~/.g5/openstack.env', help='openrc con OS_* (permisos 600)')
    p.add_argument('--internal-network', action='store_true',
                   help='permite HTTP sin TLS fuera de loopback: solo dentro de una red Docker interna sin puertos publicados')
    args = p.parse_args()
    require(bind_allowed(args.host, args.cert, args.key, args.internal_network),
            'Para escuchar en red se exige certificado y clave TLS (o --internal-network dentro de Docker)')
    os.umask(0o077)
    Path(args.state).mkdir(parents=True, exist_ok=True)
    lock = (Path(args.state) / 'api.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    config = json.loads(Path(args.config).read_text())
    if args.require_central_fabric:
        config['require_central_fabric'] = True
    env_file = Path(args.openstack_env).expanduser()
    if 'openstack' in config and env_file.exists():
        # Las variables ya presentes en el entorno (p. ej. systemd) tienen prioridad.
        for name, value in load_env_file(env_file).items():
            os.environ.setdefault(name, value)
    keys = json.loads(Path(args.keys).read_text())
    require(keys, 'Configure al menos una identidad API')
    app = Application(config, args.state, keys, args.simulate)
    server = Server((args.host, args.port), app)
    if args.cert and args.key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.cert, args.key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    app.engine.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close(); app.close()


if __name__ == '__main__':
    main()

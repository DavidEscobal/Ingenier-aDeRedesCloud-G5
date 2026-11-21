"""Utilidades comunes de las pruebas de seguridad y de excepciones contra el gateway desplegado.

Se ejecutan en el app server (el gateway solo escucha en 127.0.0.1:8000). Python 3.8, sin dependencias externas.
Las contraseñas se piden con getpass y nunca se imprimen ni se guardan.
"""
import getpass
import json
import secrets
import socket
import time
import urllib.error
import urllib.request

TEST_USERS = (('prof1', 'professor', 'Profesor de prueba 1'),
              ('prof2', 'professor', 'Profesor de prueba 2'),
              ('alumno1', 'student', 'Alumno de prueba 1'))


def call(base, method, path, token=None, body=None, raw=None, headers=None, timeout=40):
    """Devuelve (status, json_o_texto, cabeceras). `raw` manda bytes tal cual (para cuerpos malformados)."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    request = urllib.request.Request(base + path, data=data, method=method)
    request.add_header('Accept', 'application/json')
    if data is not None and not (headers and 'Content-Type' in headers):
        request.add_header('Content-Type', 'application/json')
    if token:
        request.add_header('Authorization', 'Bearer ' + token)
    for k, v in (headers or {}).items():
        request.add_header(k, v)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, payload, hdrs = response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        status, payload, hdrs = exc.code, exc.read(), dict(exc.headers)
    except (urllib.error.URLError, socket.timeout, ConnectionError) as exc:
        return None, 'sin conexión: %s' % getattr(exc, 'reason', exc), {}
    try:
        return status, json.loads(payload or b'null'), hdrs
    except ValueError:
        return status, payload.decode('utf-8', 'replace')[:200], hdrs


def login(base, username, password):
    status, body, _ = call(base, 'POST', '/v1/auth/login', body={'username': username, 'password': password})
    return body['access_token'] if status == 200 else None


def ensure_test_users(base, admin, course):
    """Crea o restablece prof1, prof2 y alumno1 con contraseñas aleatorias (no se muestran). Devuelve
    {usuario: (token, password, id)}."""
    _, courses, _ = call(base, 'GET', '/v1/iam/courses', admin)
    if not any(c.get('id') == course for c in courses or []):
        call(base, 'POST', '/v1/iam/courses', admin, {'id': course, 'name': 'Ingeniería de Redes Cloud'})
    _, users, _ = call(base, 'GET', '/v1/iam/users', admin)
    existing = {u['username']: u for u in users or []}
    out = {}
    for username, role, display in TEST_USERS:
        password = secrets.token_urlsafe(24)
        if username in existing:
            user = existing[username]
            call(base, 'POST', '/v1/iam/users/%s/password' % user['id'], admin, {'password': password})
        else:
            _, user, _ = call(base, 'POST', '/v1/iam/users', admin,
                              {'username': username, 'password': password, 'display_name': display, 'role': role})
        call(base, 'PUT', '/v1/iam/courses/%s/members/%s' % (course, user['id']), admin, {})
        out[username] = (login(base, username, password), password, user['id'])
    return out


class Reporte:
    """Imprime cada caso como una fila y guarda todo en un archivo de evidencia."""

    def __init__(self, titulo, archivo):
        self.filas, self.archivo, self.lineas = [], archivo, []
        self.out('=' * 110)
        self.out('%s — %s' % (titulo, time.strftime('%Y-%m-%d %H:%M:%S')))
        self.out('=' * 110)

    def out(self, texto=''):
        print(texto)
        self.lineas.append(texto)

    def seccion(self, nombre):
        self.out('')
        self.out('--- %s' % nombre)

    def caso(self, codigo, descripcion, esperado, status, ok, detalle=''):
        self.filas.append(ok)
        obtenido = 'HTTP %s' % status if status is not None else 'sin respuesta'
        self.out('%-5s %-8s %-62s esperado %-14s obtenido %-9s %s' % (
            'PASS' if ok else 'FAIL', codigo, descripcion[:62], esperado, obtenido, detalle))

    def cerrar(self):
        self.out('')
        self.out('Resultado: %d/%d PASS' % (sum(self.filas), len(self.filas)))
        if self.archivo:
            with open(self.archivo, 'w', encoding='utf-8') as f:
                f.write('\n'.join(self.lineas) + '\n')
            print('Evidencia guardada en %s' % self.archivo)
        return 0 if all(self.filas) else 1


def detalle(body):
    """Mensaje corto del error para mostrar en la fila (sin datos sensibles)."""
    if isinstance(body, dict) and 'detail' in body:
        d = body['detail']
        if isinstance(d, list) and d and isinstance(d[0], dict):
            return '«%s: %s»' % ('.'.join(str(x) for x in d[0].get('loc', [])[-2:]), d[0].get('msg', ''))[:70]
        return '«%s»' % str(d)[:70]
    return ''


def pedir_admin(base, usuario):
    token = login(base, usuario, getpass.getpass('Contraseña de %s: ' % usuario))
    if not token:
        raise SystemExit('No se pudo iniciar sesión como %s' % usuario)
    return token

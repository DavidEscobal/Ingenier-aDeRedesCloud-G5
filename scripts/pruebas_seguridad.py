#!/usr/bin/env python3
"""Prueba 1 del plan de pruebas: un usuario sin permisos intenta usar funciones que no le corresponden.

Ataca el sistema desplegado a través del gateway (API Gateway + módulo IAM) y muestra cómo responde:
  SEC-1  requests sin token
  SEC-2  tokens falsificados (inventado, firma alterada, «alg: none» con rol admin)
  SEC-3  token reutilizado después de cerrar sesión
  SEC-4  escalada de privilegios (alumno/profesor intentan acciones de admin)
  SEC-5  recursos de otro usuario (borradores y slices ajenos)
  SEC-6  acceso directo a los microservicios internos, saltándose el gateway
  SEC-7  fuerza bruta de login: el mismo request repetido → bloqueo 429 y registro en la auditoría

No crea VMs. Usa los usuarios de prueba prof1, prof2 y alumno1 (se crean o se les restablece la contraseña con una
aleatoria que no se muestra). La fuerza bruta va al final y bloquea a alumno1 durante 60 s.

Uso en el app server:
  python3 scripts/pruebas_seguridad.py [--admin admin123] [--salida evidencias/seguridad.txt]
"""
import argparse
import base64
import json
import subprocess
import time
import uuid

from pruebas_comun import Reporte, call, detalle, ensure_test_users, login, pedir_admin


def b64(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b'=').decode()


def ip_contenedor(nombre):
    try:
        out = subprocess.run(['docker', 'inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}',
                              nombre], capture_output=True, text=True, timeout=10).stdout.split()
        return out[0] if out else None
    except (OSError, subprocess.SubprocessError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', default='http://127.0.0.1:8000')
    ap.add_argument('--admin', default='admin123')
    ap.add_argument('--course', default='TEL141')
    ap.add_argument('--salida', default='evidencia_seguridad.txt')
    args = ap.parse_args()
    base = args.url
    admin = pedir_admin(base, args.admin)
    r = Reporte('PRUEBA 1 · SEGURIDAD: usuario sin permisos intenta usar funciones ajenas', args.salida)

    users = ensure_test_users(base, admin, args.course)
    prof1, prof2, alumno1 = users['prof1'][0], users['prof2'][0], users['alumno1'][0]
    r.out('Usuarios de prueba: prof1 y prof2 (profesor), alumno1 (alumno), curso %s' % args.course)
    if not (prof1 and prof2 and alumno1):
        r.out('No se pudieron preparar los usuarios de prueba')
        return r.cerrar()

    def esperar(codigo, desc, metodo, ruta, esperados, token=None, body=None, raw=None, headers=None):
        st, bd, hd = call(base, metodo, ruta, token, body, raw, headers)
        r.caso(codigo, desc, '/'.join(map(str, esperados)), st, st in esperados, detalle(bd))
        return st, bd, hd

    r.seccion('SEC-1 · Sin token: el gateway rechaza antes de llegar a los módulos')
    esperar('SEC-1a', 'GET /v1/slices sin token', 'GET', '/v1/slices', [401])
    esperar('SEC-1b', 'POST /v1/slices sin token', 'POST', '/v1/slices', [401],
            body={'course_id': args.course, 'spec': {}}, headers={'Idempotency-Key': uuid.uuid4().hex})
    esperar('SEC-1c', 'GET /v1/iam/users sin token (lista de usuarios)', 'GET', '/v1/iam/users', [401])

    r.seccion('SEC-2 · Tokens falsificados')
    esperar('SEC-2a', 'Token inventado', 'GET', '/v1/slices', [401], token='token-inventado-123')
    head, payload, sig = admin.split('.')
    alterado = '.'.join([head, payload, sig[:-4] + ('AAAA' if sig[-4:] != 'AAAA' else 'BBBB')])
    esperar('SEC-2b', 'Token de admin con la firma alterada', 'GET', '/v1/iam/users', [401], token=alterado)
    falso = '.'.join([b64({'alg': 'none', 'typ': 'JWT'}),
                      b64({'sub': 'atacante', 'role': 'admin', 'exp': int(time.time()) + 3600}), ''])
    esperar('SEC-2c', 'Token sin firma («alg: none») que dice rol admin', 'GET', '/v1/iam/users', [401], token=falso)

    r.seccion('SEC-3 · Token reutilizado después de cerrar sesión')
    temporal = login(base, 'alumno1', users['alumno1'][1])
    esperar('SEC-3a', 'alumno1 usa su token (sesión abierta)', 'GET', '/v1/auth/me', [200], token=temporal)
    call(base, 'POST', '/v1/auth/logout', temporal)
    esperar('SEC-3b', 'El mismo token después del logout', 'GET', '/v1/auth/me', [401], token=temporal)

    r.seccion('SEC-4 · Escalada de privilegios')
    esperar('SEC-4a', 'alumno1 intenta crear un usuario admin', 'POST', '/v1/iam/users', [403], token=alumno1,
            body={'username': 'hacker', 'password': 'Hacker-12345678', 'display_name': 'x', 'role': 'admin'})
    esperar('SEC-4b', 'alumno1 intenta cambiarse a rol admin', 'PATCH', '/v1/iam/users/' + users['alumno1'][2],
            [403], token=alumno1, body={'role': 'admin'})
    esperar('SEC-4c', 'alumno1 intenta crear un slice', 'POST', '/v1/slices', [403], token=alumno1,
            body={'course_id': args.course, 'spec': {'name': 'x', 'provider': 'linux', 'networks': [], 'vms': []}},
            headers={'Idempotency-Key': uuid.uuid4().hex})
    esperar('SEC-4d', 'alumno1 intenta leer la auditoría de IAM', 'GET', '/v1/iam/audit', [403], token=alumno1)
    esperar('SEC-4e', 'prof1 intenta crear un usuario admin', 'POST', '/v1/iam/users', [403], token=prof1,
            body={'username': 'hacker2', 'password': 'Hacker-12345678', 'display_name': 'x', 'role': 'admin'})
    esperar('SEC-4f', 'prof1 intenta crear un slice en un curso ajeno', 'POST', '/v1/slices', [403], token=prof1,
            body={'course_id': 'CURSO-AJENO', 'spec': {'name': 'x', 'provider': 'linux', 'networks': [], 'vms': []}},
            headers={'Idempotency-Key': uuid.uuid4().hex})
    esperar('SEC-4g', 'prof1 intenta importar una imagen (solo admin)', 'POST',
            '/v1/images?name=hack&disk_format=qcow2', [403], token=prof1, raw=b'\0' * 1024,
            headers={'Content-Type': 'application/octet-stream'})

    r.seccion('SEC-5 · Recursos de otro usuario')
    st, gen, _ = call(base, 'POST', '/v1/topologies/generate', prof1, {'kind': 'lineal', 'n': 2})
    st, draft, _ = call(base, 'POST', '/v1/drafts', prof1, {'topology': gen}) if st == 200 else (st, None, None)
    if st == 201 and isinstance(draft, dict) and draft.get('id'):
        did = draft['id']
        r.out('      prof1 creó el borrador %s' % did)
        esperar('SEC-5a', 'prof2 intenta leer el borrador de prof1', 'GET', '/v1/drafts/' + did, [403, 404], token=prof2)
        esperar('SEC-5b', 'prof2 intenta modificarlo', 'PUT', '/v1/drafts/' + did, [403, 404], token=prof2,
                body={'topology': gen, 'version': draft.get('version', 1)})
        esperar('SEC-5c', 'alumno1 intenta borrarlo', 'DELETE', '/v1/drafts/' + did, [403, 404], token=alumno1)
        esperar('SEC-5d', 'prof1 (dueño) sí lo lee', 'GET', '/v1/drafts/' + did, [200], token=prof1)
        call(base, 'DELETE', '/v1/drafts/' + did, prof1)
    else:
        r.out('      (no se pudo crear el borrador de prueba: HTTP %s)' % st)
    _, slices, _ = call(base, 'GET', '/v1/slices', admin)
    ajeno = next((s for s in slices or [] if s.get('status') not in ('DELETED',)), None)
    if ajeno:
        sid = ajeno['id']
        r.out('      slice del admin usado como objetivo: %s (%s)' % (sid, ajeno.get('name')))
        esperar('SEC-5e', 'prof2 intenta ver un slice ajeno', 'GET', '/v1/slices/' + sid, [403, 404], token=prof2)
        esperar('SEC-5f', 'prof2 intenta borrar un slice ajeno', 'DELETE', '/v1/slices/' + sid, [403, 404],
                token=prof2, headers={'Idempotency-Key': uuid.uuid4().hex})
        vm = (ajeno.get('vms') or [{}])[0].get('name', 'vm1') if isinstance(ajeno.get('vms'), list) else 'vm1'
        esperar('SEC-5g', 'alumno1 intenta abrir la consola de una VM ajena', 'POST',
                '/v1/slices/%s/vms/%s/console' % (sid, vm), [403, 404], token=alumno1)
    else:
        r.out('      (no hay slices activos del admin para probar SEC-5e..g)')

    r.seccion('SEC-6 · Acceso directo a los microservicios internos (saltándose el gateway)')
    for nombre, ruta in (('g5-app-slice-manager-1', '/v1/slices'), ('g5-app-vm-placement-1', '/v1/placements'),
                         ('g5-app-monitoring-1', '/v1/monitoring/state?provider=linux'),
                         ('g5-app-iam-1', '/v1/iam/users')):
        ip = ip_contenedor(nombre)
        if not ip:
            r.out('      (%s: no se pudo obtener su IP interna)' % nombre)
            continue
        metodo = 'POST' if 'placements' in ruta else 'GET'
        st, bd, _ = call('http://%s:8000' % ip, metodo, ruta, body={} if metodo == 'POST' else None, timeout=5)
        r.caso('SEC-6', '%s %s sin credenciales (red interna)' % (nombre.replace('g5-app-', '').replace('-1', ''), ruta.split('?')[0]),
               '401/403', st, st in (401, 403), detalle(bd))
    try:
        publicados = subprocess.run(['docker', 'ps', '--format', '{{.Names}} {{.Ports}}'], capture_output=True,
                                    text=True, timeout=10).stdout.splitlines()
        r.out('      Puertos publicados en el host (solo el gateway y la web, en 127.0.0.1):')
        for linea in publicados:
            if '->' in linea:
                r.out('        ' + linea)
    except (OSError, subprocess.SubprocessError):
        pass

    r.seccion('SEC-7 · Fuerza bruta: el mismo login con contraseña incorrecta, 8 veces seguidas')
    # IAM cuenta todos los intentos de login de un usuario en una ventana de 60 s (también los correctos que hizo
    # este script al preparar a alumno1): se espera a que se vacíe para que el conteo empiece en cero.
    print('      (esperando 61 s a que se vacíe la ventana de intentos de alumno1...)')
    time.sleep(61)
    for i in range(1, 9):
        st, bd, hd = call(base, 'POST', '/v1/auth/login', body={'username': 'alumno1', 'password': 'incorrecta-%d' % i})
        esperado = [401] if i <= 5 else [429]
        extra = ('Retry-After=%s' % hd.get('Retry-After')) if st == 429 else ''
        r.caso('SEC-7', 'Intento %d de login de alumno1 con contraseña incorrecta' % i, str(esperado[0]), st,
               st in esperado, extra or detalle(bd))
    st, bd, _ = call(base, 'POST', '/v1/auth/login', body={'username': 'alumno1', 'password': users['alumno1'][1]})
    r.caso('SEC-7', 'Ahora con la contraseña CORRECTA, durante el bloqueo', '429', st, st == 429, detalle(bd))
    _, filas, _ = call(base, 'GET', '/v1/iam/audit?limit=40', admin)
    eventos = [f for f in filas or [] if f.get('action') == 'login' and f.get('outcome') in ('denied', 'rate_limited')]
    r.out('      Auditoría de IAM (últimos intentos de login registrados):')
    for f in eventos[:10]:
        r.out('        %s  login  %s' % (time.strftime('%H:%M:%S', time.localtime(f['at'])), f['outcome']))
    r.caso('SEC-7', 'La auditoría registra los intentos bloqueados (rate_limited)', 'registro',
           200 if eventos else None, any(f['outcome'] == 'rate_limited' for f in eventos))
    return r.cerrar()


if __name__ == '__main__':
    raise SystemExit(main())

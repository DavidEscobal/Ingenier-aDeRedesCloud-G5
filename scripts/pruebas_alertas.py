#!/usr/bin/env python3
"""Provoca alertas reales de observabilidad y comprueba que llegan a la página Alertas (GET /v1/alerts).

Pruebas (una por ejecución, para no mezclar efectos):
  seguridad  LoginFuerzaBruta, AccesosDenegadosRepetidos y TokensInvalidosEnGateway. No crea VMs: usa un usuario
             de prueba propio (alertas.alumno, rol alumno; se crea si no existe y su contraseña aleatoria no se
             muestra). No toca prof1, prof2 ni alumno1.
  rechazo    PlacementRechaza: 3 slices OpenStack que no caben (8 vCPU / 8 GB por VM). El VM Placement los rechaza
             con 409 antes de desplegar: no se crea nada.
  fallido    SliceFallido: slice OpenStack de 1 VM CirrOS con un tamaño sin flavor (1 vCPU / 640 MB / 1 GB) y
             create_flavors desactivado: el despliegue falla y la compensación borra lo creado (FAILED_CLEANED).
  ram        RamComprometidaAlta: slice OpenStack de 3 VMs CirrOS de 1 GB que el placement junta en un worker
             (>85 % de su RAM). Queda READY --hold s (por defecto 480) y luego se borra.
  cpu        CpuAlta: slice Linux de 1 VM CirrOS de 4 vCPU. Durante --hold s (por defecto 540) hay que abrir su
             consola en la web y cargar la CPU (el script imprime el comando). Luego se borra.
  estado     Solo muestra las alertas activas.

Uso en el app server (el gateway escucha en 127.0.0.1:8000):
  python3 scripts/pruebas_alertas.py seguridad [--admin admin123] [--espera 300]
"""
import argparse
import secrets
import sys
import time
import uuid

from pruebas_comun import call, login, pedir_admin

USUARIO_PRUEBA = 'alertas.alumno'
FINAL = {'READY', 'FAILED', 'FAILED_CLEANED', 'DELETED', 'ERROR'}
ESPERADAS = {'seguridad': {'LoginFuerzaBruta', 'AccesosDenegadosRepetidos', 'TokensInvalidosEnGateway'},
             'rechazo': {'PlacementRechaza'}, 'fallido': {'SliceFallido'},
             'ram': {'RamComprometidaAlta'}, 'cpu': {'CpuAlta'}}


def log(msg):
    print('%s  %s' % (time.strftime('%H:%M:%S'), msg), flush=True)


def alertas(base, admin):
    st, body, _ = call(base, 'GET', '/v1/alerts?state=active', admin)
    return (body or {}).get('alerts', []) if st == 200 else None


def mostrar(lista):
    if not lista:
        log('   (sin alertas activas)')
    for a in lista:
        log('   [%s] %-26s %s' % (a.get('severity'), a.get('alertname'), a.get('summary')))


def esperar_alertas(base, admin, esperadas, segundos, durante=None):
    """Consulta /v1/alerts cada 15 s hasta ver todas las esperadas o agotar el tiempo."""
    log('Esperando hasta %d s a que aparezcan: %s' % (segundos, ', '.join(sorted(esperadas))))
    inicio, vistas = time.time(), set()
    while time.time() - inicio < segundos:
        if durante:
            durante()
        lista = alertas(base, admin)
        if lista is None:
            log('   no se pudo leer /v1/alerts')
        else:
            nuevas = {a['alertname'] for a in lista if a.get('status') == 'firing'} & esperadas
            for n in sorted(nuevas - vistas):
                log('   ✔ %s activa (a los %d s)' % (n, time.time() - inicio))
            vistas |= nuevas
            if vistas >= esperadas:
                break
        time.sleep(15)
    faltan = esperadas - vistas
    log('Resultado: %d/%d alertas vistas en la página Alertas%s' % (
        len(vistas), len(esperadas), '' if not faltan else ' — faltan: ' + ', '.join(sorted(faltan))))
    mostrar(alertas(base, admin) or [])
    return not faltan


# --------------------------------------------------------------------------------------------- seguridad
def usuario_prueba(base, admin, curso):
    _, usuarios, _ = call(base, 'GET', '/v1/iam/users', admin)
    u = next((x for x in usuarios or [] if x.get('username') == USUARIO_PRUEBA), None)
    clave = secrets.token_urlsafe(24)
    if u:
        call(base, 'POST', '/v1/iam/users/%s/password' % u['id'], admin, {'password': clave})
    else:
        st, u, _ = call(base, 'POST', '/v1/iam/users', admin, {'username': USUARIO_PRUEBA, 'password': clave,
                                                               'display_name': 'Usuario de prueba de alertas',
                                                               'role': 'student'})
        if st != 201:
            raise SystemExit('No se pudo crear %s: HTTP %s' % (USUARIO_PRUEBA, st))
        log('Usuario %s creado (rol alumno)' % USUARIO_PRUEBA)
    return clave


def prueba_seguridad(args, admin):
    clave = usuario_prueba(args.url, admin, args.course)

    log('1/3 TokensInvalidosEnGateway: 25 peticiones con tokens inventados (umbral: 20 en 5 min)')
    codigos = [call(args.url, 'GET', '/v1/slices', 'token-falso-%d-%s' % (i, uuid.uuid4().hex[:8]))[0]
               for i in range(25)]
    log('   respuestas: %s' % {c: codigos.count(c) for c in set(codigos)})

    log('2/3 AccesosDenegadosRepetidos: %s intenta 12 veces leer la auditoría (solo admin; umbral: 10 en 10 min)'
        % USUARIO_PRUEBA)
    token = login(args.url, USUARIO_PRUEBA, clave)
    if not token:
        raise SystemExit('No se pudo iniciar sesión como %s' % USUARIO_PRUEBA)
    codigos = [call(args.url, 'GET', '/v1/iam/audit', token)[0] for _ in range(12)]
    log('   respuestas: %s' % {c: codigos.count(c) for c in set(codigos)})
    call(args.url, 'POST', '/v1/auth/logout', token)

    log('3/3 LoginFuerzaBruta: 8 logins de %s con contraseña incorrecta (umbral: 5 en 5 min)' % USUARIO_PRUEBA)
    codigos = [call(args.url, 'POST', '/v1/auth/login', body={'username': USUARIO_PRUEBA,
                                                               'password': 'incorrecta-%d' % i})[0]
               for i in range(8)]
    log('   respuestas: %s  (401 = denegado, 429 = bloqueado por límite)' % codigos)
    return esperar_alertas(args.url, admin, ESPERADAS['seguridad'], args.espera)


# --------------------------------------------------------------------------------------------- slices
def spec_os(nombre, n, vcpus, ram, disco):
    return {'name': nombre, 'provider': 'openstack',
            'networks': [{'name': 'lan', 'cidr': '192.168.71.0/27', 'dhcp': True}],
            'vms': [{'name': 'vm%d' % (i + 1), 'image': 'cirros', 'vcpus': vcpus, 'memory_mb': ram,
                     'disk_gb': disco, 'nics': [{'network': 'lan', 'ip': '192.168.71.%d' % (10 + i)}]}
                    for i in range(n)]}


def spec_linux(nombre, vcpus, ram, disco):
    return {'name': nombre, 'provider': 'linux',
            'networks': [{'name': 'lan', 'cidr': '192.168.72.0/27', 'cvid': 172, 'dhcp': False}],
            'vms': [{'name': 'vm1', 'image': 'cirros', 'vcpus': vcpus, 'memory_mb': ram, 'disk_gb': disco,
                     'nics': [{'network': 'lan', 'ip': '192.168.72.10'}]}]}


def crear(args, admin, spec):
    st, body, _ = call(args.url, 'POST', '/v1/slices', admin, {'course_id': args.course, 'spec': spec},
                       headers={'Idempotency-Key': uuid.uuid4().hex})
    return st, body


def estado(args, admin, sid, finales=FINAL, timeout=600):
    inicio, ultimo, body = time.time(), None, None
    while time.time() - inicio < timeout:
        st, body, _ = call(args.url, 'GET', '/v1/slices/' + sid, admin)
        s = body.get('status') if st == 200 and isinstance(body, dict) else 'HTTP %s' % st
        if s != ultimo:
            log('   slice %s… estado=%s' % (sid[:8], s))
            ultimo = s
        if s in finales:
            return s, body
        time.sleep(5)
    return 'TIMEOUT', body


def borrar(args, admin, sid):
    st, _, _ = call(args.url, 'DELETE', '/v1/slices/' + sid, admin, headers={'Idempotency-Key': uuid.uuid4().hex})
    log('Borrando el slice (HTTP %s)…' % st)
    s, _ = estado(args, admin, sid, FINAL - {'READY'})
    log('   estado final: %s' % s)


def prueba_rechazo(args, admin):
    log('PlacementRechaza: 3 slices OpenStack de 3 VMs de 8 vCPU / 8 GB (no caben en ningún worker)')
    # Sin 7e7a026 desplegado, la serie de rechazos nace con el primero y increase() no lo ve: un rechazo previo
    # la crea y se espera a que Prometheus la lea (raspa cada 15 s) antes de los 3 que cuentan.
    st, _ = crear(args, admin, spec_os('alerta-rechazo-0', 3, 8, 8192, 1))
    log('   rechazo previo (crea la serie): HTTP %s; esperando 40 s…' % st)
    time.sleep(40)
    for i in range(3):
        st, body = crear(args, admin, spec_os('alerta-rechazo-%d' % (i + 1), 3, 8, 8192, 1))
        log('   intento %d: HTTP %s %s' % (i + 1, st, (body or {}).get('detail', '') if isinstance(body, dict) else ''))
        if st == 202:   # no debería pasar; si pasa, no dejar nada vivo
            borrar(args, admin, body['slice_id'])
    return esperar_alertas(args.url, admin, ESPERADAS['rechazo'], args.espera)


def prueba_fallido(args, admin):
    log('SliceFallido: slice OpenStack de 1 VM 1 vCPU / 640 MB / 1 GB (sin flavor; create_flavors desactivado)')
    st, body = crear(args, admin, spec_os('alerta-fallido', 1, 1, 640, 1))
    log('   creación: HTTP %s' % st)
    if st != 202:
        log('   no se aceptó el slice: %s' % body)
        return False
    sid = body['slice_id']
    s, detalle = estado(args, admin, sid)
    for ev in (detalle or {}).get('events', [])[-4:]:
        log('   evento %s: %s' % (ev.get('event'), (ev.get('detail') or '')[:100]))
    if s == 'READY':
        log('   ¡Ojo! sí existe un flavor de ese tamaño: el slice se desplegó. Se borra y la prueba no aplica.')
        borrar(args, admin, sid)
        return False
    return esperar_alertas(args.url, admin, ESPERADAS['fallido'], args.espera)


def prueba_con_hold(args, admin, spec, esperada, aviso=None):
    st, body = crear(args, admin, spec)
    log('   creación: HTTP %s' % st)
    if st != 202:
        log('   no se aceptó el slice: %s' % body)
        return False
    sid = body['slice_id']
    log('   plan del placement: %s' % (body.get('placement') or {}).get('plan'))
    try:
        s, _ = estado(args, admin, sid)
        if s != 'READY':
            log('   el slice no llegó a READY (%s)' % s)
            return False
        if aviso:
            aviso(sid)
        return esperar_alertas(args.url, admin, {esperada}, args.hold)
    finally:
        borrar(args, admin, sid)
        log('Tras borrar, la alerta pasa a «Resuelta» en unos minutos (marcar «Incluir resueltas»).')


def prueba_ram(args, admin):
    log('RamComprometidaAlta: slice OpenStack de 3 VMs CirrOS de 1 vCPU / 1 GB / 4 GB (umbral: 85 %% durante 5 min)')
    return prueba_con_hold(args, admin, spec_os('alerta-ram', 3, 1, 1024, 4), 'RamComprometidaAlta')


def prueba_cpu(args, admin):
    log('CpuAlta: slice Linux de 1 VM CirrOS de 4 vCPU / 512 MB / 1 GB (umbral: 85 %% de la CPU del servidor, 5 min)')

    def aviso(sid):
        log('>>> AHORA: en la web, abre la consola de vm1 del slice %s… (usuario cirros) y ejecuta:' % sid[:8])
        log('>>>   for i in 1 2 3 4; do (while :; do :; done) & done')
        log('>>> Para detener la carga al final: kill $(jobs -p)   (el borrado del slice también la detiene)')
    return prueba_con_hold(args, admin, spec_linux('alerta-cpu', 4, 512, 1), 'CpuAlta', aviso)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('prueba', choices=['seguridad', 'rechazo', 'fallido', 'ram', 'cpu', 'estado'])
    ap.add_argument('--url', default='http://127.0.0.1:8000')
    ap.add_argument('--admin', default='admin123')
    ap.add_argument('--course', default='TEL141')
    ap.add_argument('--espera', type=int, default=240, help='segundos máximos esperando la alerta')
    ap.add_argument('--hold', type=int, default=None, help='segundos con el slice READY (ram, cpu)')
    args = ap.parse_args()
    if args.hold is None:
        args.hold = 540 if args.prueba == 'cpu' else 480
    admin = pedir_admin(args.url, args.admin)
    try:
        if args.prueba == 'estado':
            mostrar(alertas(args.url, admin) or [])
            return 0
        ok = {'seguridad': prueba_seguridad, 'rechazo': prueba_rechazo, 'fallido': prueba_fallido,
              'ram': prueba_ram, 'cpu': prueba_cpu}[args.prueba](args, admin)
        return 0 if ok else 1
    finally:
        call(args.url, 'POST', '/v1/auth/logout', admin)


if __name__ == '__main__':
    sys.exit(main())

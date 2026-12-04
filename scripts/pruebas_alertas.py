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
  estres     Estrés de los nodos con stress-ng (--cluster linux | openstack). Crea un slice Ubuntu con Internet,
             espera a que se ejecute stress-ng en la consola de cada VM (el script imprime los comandos), vigila las
             alertas, y cuando la CPU del servidor pasa el límite pide 3 slices pequeños fijados en ese servidor
             para que el VM Placement los rechace. Al terminar (--hold s, por defecto 1200, o Ctrl+C) borra todo.
               linux:     1 VM Ubuntu 20.04 de 3 vCPU / 2560 MB / 2,5 GB → RamRealAlta, PlacementRechaza y CpuAlta
                          si la carga pasa el 85 % (4 núcleos; el placement no admite una VM que pida más
                          de 85 % × 4 = 3,4 núcleos, así que 4 vCPU no caben).
               openstack: 3 VMs Ubuntu 24.04 de 1 vCPU / 1 GB / 4 GB en un worker → RamComprometidaAlta,
                          PlacementRechaza y CpuAlta si la carga del worker pasa el 85 % (4 núcleos, 3 vCPU).
  estado     Solo muestra las alertas activas.

Uso en el app server (el gateway escucha en 127.0.0.1:8000):
  python3 scripts/pruebas_alertas.py seguridad [--admin admin123] [--espera 300]
  python3 scripts/pruebas_alertas.py estres --cluster linux [--guest-user alumno]
"""
import argparse
import getpass
import secrets
import sys
import time
import uuid

from pruebas_comun import call, login

USUARIO_PRUEBA = 'alertas.alumno'
FINAL = {'READY', 'FAILED', 'FAILED_CLEANED', 'DELETED', 'ERROR'}
ESPERADAS = {'seguridad': {'LoginFuerzaBruta', 'AccesosDenegadosRepetidos', 'TokensInvalidosEnGateway'},
             'rechazo': {'PlacementRechaza'}, 'fallido': {'SliceFallido'}}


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


# --------------------------------------------------------------------------------------------- estrés de los nodos
class Sesion:
    """Token de admin que se renueva solo: el estrés dura más que la vida del token (15 min)."""

    def __init__(self, url, usuario, clave):
        self.url, self.usuario, self.clave, self.t, self.tok = url, usuario, clave, 0, None

    def __call__(self):
        if not self.tok or time.time() - self.t > 600:
            nuevo = login(self.url, self.usuario, self.clave)
            if nuevo:
                self.tok, self.t = nuevo, time.time()
        return self.tok


ESTRES = {
    'linux': {
        'spec': {'name': 'estres-linux', 'provider': 'linux', 'networks': [{'name': 'lan'}],
                 'vms': [{'name': 'vm1', 'image': 'focal-server-cloudimg-amd64', 'vcpus': 3, 'memory_mb': 2560,
                          'disk_gb': 2.5, 'internet': True, 'nics': [{'network': 'lan'}]}]},
        'sonda': {'name': 'sonda-placement', 'provider': 'linux', 'networks': [{'name': 'lan'}],
                  'vms': [{'name': 'vm1', 'image': 'cirros-062', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                           'nics': [{'network': 'lan'}]}]},
        'comando': 'stress-ng --cpu 3 --vm 1 --vm-bytes 85% --hdd 1 --hdd-bytes 512M --timeout 15m --metrics-brief',
        'esperadas': {'CpuAlta', 'RamRealAlta', 'PlacementRechaza'},
    },
    'openstack': {
        'spec': {'name': 'estres-openstack', 'provider': 'openstack',
                 'networks': [{'name': 'lan', 'cidr': '192.168.73.0/27', 'dhcp': False}],
                 'vms': [{'name': 'vm%d' % i, 'image': 'ubuntu-24.04-minimal-cloudimg-amd64', 'vcpus': 1,
                          'memory_mb': 1024, 'disk_gb': 4, 'internet': True,
                          'nics': [{'network': 'lan', 'ip': '192.168.73.%d' % (9 + i)}]} for i in (1, 2, 3)]},
        'sonda': {'name': 'sonda-placement', 'provider': 'openstack',
                  'networks': [{'name': 'lan', 'cidr': '192.168.74.0/27', 'dhcp': False}],
                  'vms': [{'name': 'vm1', 'image': 'cirros', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                           'nics': [{'network': 'lan', 'ip': '192.168.74.10'}]}]},
        'comando': 'stress-ng --cpu 1 --vm 1 --vm-bytes 70% --hdd 1 --hdd-bytes 512M --timeout 15m --metrics-brief',
        'esperadas': {'RamComprometidaAlta', 'CpuAlta', 'PlacementRechaza'},
    },
}


def sondear_placement(args, ses, cfg, host):
    """3 slices pequeños fijados en el servidor estresado: el VM Placement debe rechazarlos (409, sin desplegar)."""
    log('Sonda del VM Placement: 3 slices de 1 VM CirrOS fijada en %s' % host)
    for i in range(3):
        spec = json_copy(cfg['sonda'])
        spec['vms'][0]['host'] = host
        st, body = crear(args, ses(), spec)
        motivo = body.get('detail', '') if isinstance(body, dict) else ''
        log('   intento %d: HTTP %s %s' % (i + 1, st, str(motivo)[:150]))
        if st == 202:   # el servidor aún tenía sitio: no dejar la sonda viva
            log('   (el placement la aceptó: el servidor todavía tiene capacidad; se borra)')
            estado(args, ses(), body['slice_id'])
            borrar(args, ses(), body['slice_id'])
        time.sleep(3)


def json_copy(obj):
    import json
    return json.loads(json.dumps(obj))


def prueba_estres(args, ses):
    cfg = ESTRES[args.cluster]
    clave_vm = getpass.getpass('Contraseña para el usuario %s de las VMs (8+ caracteres): ' % args.guest_user)
    if clave_vm != getpass.getpass('Repítela: ') or len(clave_vm) < 8:
        log('Las contraseñas no coinciden o son muy cortas')
        return False
    spec = json_copy(cfg['spec'])
    log('Estrés en %s: %d VM(s) %s' % (args.cluster, len(spec['vms']), ', '.join(
        '%s %d vCPU/%d MB/%s GB' % (v['name'], v['vcpus'], v['memory_mb'], v['disk_gb']) for v in spec['vms'])))
    st, body, _ = call(args.url, 'POST', '/v1/slices', ses(), {
        'course_id': args.course, 'spec': spec,
        'guest': {'username': args.guest_user, 'password': clave_vm, 'ssh_authorized_keys': []}},
        headers={'Idempotency-Key': uuid.uuid4().hex})
    clave_vm = None
    if st != 202:
        log('   no se aceptó el slice: HTTP %s %s' % (st, body))
        return False
    sid = body['slice_id']
    plan = (body.get('placement') or {}).get('plan') or {}
    log('   slice %s… plan del placement: %s' % (sid[:8], plan))
    vistas, sondeado = set(), False
    try:
        s, detalle = estado(args, ses(), sid, timeout=900)
        if s != 'READY':
            log('   el slice no llegó a READY (%s)' % s)
            return False
        hosts = sorted({v.get('host') for v in (detalle or {}).get('vms', []) if v.get('host')} or set(plan.values()))
        host = hosts[0] if hosts else None
        log('=' * 100)
        log('AHORA, en la web (Slices → %s… → consola de cada VM), con el usuario %s:' % (sid[:8], args.guest_user))
        log('  1) sudo apt-get update && sudo apt-get install -y stress-ng')
        log('  2) %s' % cfg['comando'])
        log('Servidor(es) del slice: %s. Mira Grafana → G5 Capacidad mientras tanto.' % ', '.join(hosts))
        log('CpuAlta / RamRealAlta / RamComprometidaAlta exigen 5 min seguidos sobre el 85 %%. Ctrl+C termina y borra.')
        log('=' * 100)
        inicio = time.time()
        while time.time() - inicio < args.hold:
            lista = alertas(args.url, ses()) or []
            activas = {a['alertname']: a for a in lista if a.get('status') == 'firing'}
            for n in sorted(set(activas) - vistas):
                log('   ✔ %-22s %s (a los %d s)' % (n, activas[n].get('summary'), time.time() - inicio))
            vistas |= set(activas)
            minutos = (time.time() - inicio) / 60
            if host and not sondeado and ('CpuAlta' in vistas or minutos > 8):
                sondear_placement(args, ses, cfg, host)
                sondeado = True
            if cfg['esperadas'] <= vistas and sondeado:
                log('Se vieron todas las alertas esperadas.')
                break
            time.sleep(15)
        faltan = cfg['esperadas'] - vistas
        log('Resultado: %d/%d esperadas%s. Otras vistas: %s' % (
            len(cfg['esperadas'] & vistas), len(cfg['esperadas']),
            '' if not faltan else ' — faltan: ' + ', '.join(sorted(faltan)),
            ', '.join(sorted(vistas - cfg['esperadas'])) or 'ninguna'))
        return not faltan
    except KeyboardInterrupt:
        log('Interrumpido: se borra el slice.')
        return False
    finally:
        borrar(args, ses(), sid)
        log('Tras borrar, las alertas pasan a «Resuelta» en unos minutos (marcar «Incluir resueltas»).')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('prueba', choices=['seguridad', 'rechazo', 'fallido', 'estres', 'estado'])
    ap.add_argument('--url', default='http://127.0.0.1:8000')
    ap.add_argument('--admin', default='admin123')
    ap.add_argument('--course', default='TEL141')
    ap.add_argument('--espera', type=int, default=240, help='segundos máximos esperando la alerta')
    ap.add_argument('--cluster', choices=['linux', 'openstack'], help='clúster del estrés')
    ap.add_argument('--guest-user', default='alumno', help='usuario de las VMs Ubuntu del estrés')
    ap.add_argument('--hold', type=int, default=1200, help='segundos máximos de estrés antes de borrar')
    args = ap.parse_args()
    if args.prueba == 'estres' and not args.cluster:
        ap.error('estres necesita --cluster linux u openstack')
    clave = getpass.getpass('Contraseña de %s: ' % args.admin)
    ses = Sesion(args.url, args.admin, clave)
    if not ses():
        raise SystemExit('No se pudo iniciar sesión como %s' % args.admin)
    try:
        if args.prueba == 'estado':
            mostrar(alertas(args.url, ses()) or [])
            return 0
        if args.prueba == 'estres':
            return 0 if prueba_estres(args, ses) else 1
        ok = {'seguridad': prueba_seguridad, 'rechazo': prueba_rechazo,
              'fallido': prueba_fallido}[args.prueba](args, ses())
        return 0 if ok else 1
    finally:
        call(args.url, 'POST', '/v1/auth/logout', ses.tok)


if __name__ == '__main__':
    sys.exit(main())

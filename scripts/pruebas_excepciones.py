#!/usr/bin/env python3
"""Prueba 2 del plan de pruebas: manejo de excepciones ante solicitudes malformadas.

Manda al gateway solicitudes inválidas (JSON roto, tipos incorrectos, campos que faltan o sobran, cuerpos gigantes,
Content-Type equivocado, IDs inexistentes, métodos no permitidos, valores imposibles). Cada módulo debe atrapar la
excepción y responder un 4xx con un mensaje claro: nunca un 500 (excepción no manejada). Al final comprueba que no
quedó nada creado (slices y borradores).

  --dependencia   modo aparte: con un microservicio detenido a propósito, comprueba que el gateway responde 503
                  (dependencia caída, controlado) y no 500.

No crea VMs: todas las solicitudes de slices son inválidas a propósito; si alguna se aceptara (202), se borra al
instante y la prueba falla.

Uso en el app server:
  python3 scripts/pruebas_excepciones.py [--usuario admin123] [--salida evidencias/excepciones.txt]
"""
import argparse
import json
import uuid

from pruebas_comun import Reporte, call, detalle, pedir_admin

LINUX = {'name': 'prueba', 'provider': 'linux', 'networks': [{'name': 'l1'}],
         'vms': [{'name': 'vm1', 'image': 'cirros-062', 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                  'nics': [{'network': 'l1'}]}]}


def vm(**cambios):
    spec = json.loads(json.dumps(LINUX))
    spec['vms'][0].update(cambios)
    return spec


def casos(course):
    """(código, descripción, método, ruta, cuerpo JSON | bytes, cabeceras extra, esperados, requiere token)."""
    k = lambda: {'Idempotency-Key': uuid.uuid4().hex}
    gigante = b'{"course_id": "TEL141", "spec": {"name": "' + b'x' * (3 * 1024 * 1024) + b'"}}'
    return [
        # --- Login (gateway → IAM)
        ('EXC-01', 'Login con JSON roto', 'POST', '/v1/auth/login', b'{"username": "admin', None, [422], False),
        ('EXC-02', 'Login sin cuerpo', 'POST', '/v1/auth/login', b'', None, [422], False),
        ('EXC-03', 'Login sin el campo password', 'POST', '/v1/auth/login', {'username': 'x'}, None, [422], False),
        ('EXC-04', 'Login con usuario de tipo número', 'POST', '/v1/auth/login', {'username': 123, 'password': 1},
         None, [422], False),
        ('EXC-05', 'Login con usuario de 10 000 caracteres', 'POST', '/v1/auth/login',
         {'username': 'a' * 10000, 'password': 'x'}, None, [401, 422], False),
        ('EXC-06', 'Login con Content-Type text/plain', 'POST', '/v1/auth/login', b'username=admin&password=x',
         {'Content-Type': 'text/plain'}, [415, 422], False),
        # --- Slices (gateway → slice-manager → placement → platform-manager)
        ('EXC-07', 'Crear slice con JSON roto', 'POST', '/v1/slices', b'{"course_id": "TEL141", "spec": {',
         k(), [422], True),
        ('EXC-08', 'Crear slice sin el campo spec', 'POST', '/v1/slices', {'course_id': course}, k(), [422], True),
        ('EXC-09', 'Crear slice sin Idempotency-Key', 'POST', '/v1/slices', {'course_id': course, 'spec': LINUX},
         None, [422], True),
        ('EXC-10', 'Crear slice con un campo inyectado ("owner": "admin")', 'POST', '/v1/slices',
         {'course_id': course, 'spec': vm(vcpus=0), 'owner': 'admin'}, k(), [422], True),
        ('EXC-11', 'VM con vcpus = "dos" (tipo incorrecto)', 'POST', '/v1/slices',
         {'course_id': course, 'spec': vm(vcpus='dos')}, k(), [409, 422], True),
        ('EXC-12', 'VM con 0 vCPU', 'POST', '/v1/slices', {'course_id': course, 'spec': vm(vcpus=0)}, k(),
         [409, 422], True),
        ('EXC-13', 'VM con 99 999 GB de disco (no cabe en ningún servidor)', 'POST', '/v1/slices',
         {'course_id': course, 'spec': vm(disk_gb=99999)}, k(), [409, 422], True),
        ('EXC-14', 'Proveedor inexistente ("aws")', 'POST', '/v1/slices',
         {'course_id': course, 'spec': dict(vm(vcpus=0), provider='aws')}, k(), [409, 422], True),
        ('EXC-15', 'NIC conectada a una red que no existe', 'POST', '/v1/slices',
         {'course_id': course, 'spec': vm(vcpus=0, nics=[{'network': 'no-existe'}])}, k(), [409, 422], True),
        ('EXC-16', 'Cuerpo de 3 MB', 'POST', '/v1/slices', gigante, k(), [413, 422], True),
        ('EXC-17', 'Consultar un slice que no existe', 'GET', '/v1/slices/' + 'f' * 32, None, None, [404], True),
        ('EXC-18', 'ID de slice con formato inválido ("../../etc/passwd")', 'GET', '/v1/slices/..%2F..%2Fetc%2Fpasswd',
         None, None, [404, 422], True),
        ('EXC-19', 'Borrar un slice que no existe', 'DELETE', '/v1/slices/' + 'f' * 32, None, k(), [404], True),
        ('EXC-20', 'Consola de una VM de un slice que no existe', 'POST', '/v1/slices/%s/vms/vm1/console' % ('f' * 32),
         None, None, [404], True),
        ('EXC-21', 'Método no permitido: PUT /v1/slices', 'PUT', '/v1/slices', {}, None, [405], True),
        # --- Topologías y borradores (gateway → topology-manager)
        ('EXC-22', 'Generar topología de tipo inexistente', 'POST', '/v1/topologies/generate',
         {'kind': 'hexagono', 'n': 3}, None, [422], True),
        ('EXC-23', 'Generar topología con n = -5', 'POST', '/v1/topologies/generate', {'kind': 'lineal', 'n': -5},
         None, [422], True),
        ('EXC-24', 'Operación de topología inexistente', 'POST', '/v1/topologies/hackear', {}, None, [404, 422], True),
        ('EXC-25', 'Guardar borrador sin topología', 'POST', '/v1/drafts', {'nombre': 'x'}, None, [422], True),
        ('EXC-26', 'Actualizar un borrador que no existe', 'PUT', '/v1/drafts/' + 'a' * 32,
         {'topology': {'name': 'x', 'nodes': [], 'segments': []}, 'version': 1}, None, [404, 422], True),
        # --- IAM (gateway → IAM)
        ('EXC-27', 'Crear usuario con rol inexistente ("superadmin")', 'POST', '/v1/iam/users',
         {'username': 'prueba-exc', 'password': 'Prueba-123456789', 'display_name': 'x', 'role': 'superadmin'},
         None, [422], True),
        ('EXC-28', 'Crear usuario duplicado (admin123)', 'POST', '/v1/iam/users',
         {'username': 'admin123', 'password': 'Prueba-123456789', 'display_name': 'x', 'role': 'student'},
         None, [409, 422], True),
        ('EXC-29', 'Matricular un usuario inexistente', 'PUT', '/v1/iam/courses/%s/members/no-existe' % course, {},
         None, [404, 422], True),
        # --- Monitoreo e imágenes
        ('EXC-30', 'Historial de monitoreo con minutos = "abc"', 'GET', '/v1/monitoring/history?host=server1&minutes=abc', None,
         None, [422], True),
        ('EXC-31', 'Importar imagen sin nombre', 'POST', '/v1/images', b'\0' * 1024,
         {'Content-Type': 'application/octet-stream'}, [422], True),
        ('EXC-32', 'Ruta que no existe', 'GET', '/v1/no-existe', None, None, [404], True),
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', default='http://127.0.0.1:8000')
    ap.add_argument('--usuario', default='admin123')
    ap.add_argument('--course', default='TEL141')
    ap.add_argument('--dependencia', action='store_true', help='solo la prueba de dependencia caída (503)')
    ap.add_argument('--salida', default='evidencia_excepciones.txt')
    args = ap.parse_args()
    base = args.url
    token = pedir_admin(base, args.usuario)

    if args.dependencia:
        r = Reporte('PRUEBA 2 · EXCEPCIONES: microservicio caído → respuesta controlada', args.salida)
        for codigo, desc, ruta in (('DEP-1', 'Listar slices con el slice-manager caído', '/v1/slices'),
                                   ('DEP-2', 'Listar borradores con el topology-manager caído', '/v1/drafts'),
                                   ('DEP-3', 'Estado de salud del sistema (/readyz)', '/readyz')):
            st, bd, _ = call(base, 'GET', ruta, token)
            r.caso(codigo, desc, '<500 o 502/503/504', st, st is not None and (st < 500 or st in (502, 503, 504)),
                   detalle(bd))
        return r.cerrar()

    r = Reporte('PRUEBA 2 · EXCEPCIONES: solicitudes malformadas → 4xx con mensaje, nunca 500', args.salida)
    _, antes_s, _ = call(base, 'GET', '/v1/slices', token)
    _, antes_d, _ = call(base, 'GET', '/v1/drafts', token)
    quinientos = 0
    for codigo, desc, metodo, ruta, cuerpo, cabeceras, esperados, auth in casos(args.course):
        raw = cuerpo if isinstance(cuerpo, (bytes, bytearray)) else None
        body = None if raw is not None else cuerpo
        st, bd, _ = call(base, metodo, ruta, token if auth else None, body, raw, cabeceras)
        if st == 202 and isinstance(bd, dict) and bd.get('slice_id'):  # no debería pasar: se deshace al instante
            call(base, 'DELETE', '/v1/slices/' + bd['slice_id'], token, headers={'Idempotency-Key': uuid.uuid4().hex})
        if st is not None and st >= 500:
            quinientos += 1
        con_mensaje = isinstance(bd, dict) and 'detail' in bd
        ok = st in esperados and con_mensaje
        r.caso(codigo, desc, '/'.join(map(str, esperados)), st, ok, detalle(bd) if con_mensaje else '(sin mensaje)')

    r.seccion('Verificación final')
    _, despues_s, _ = call(base, 'GET', '/v1/slices', token)
    _, despues_d, _ = call(base, 'GET', '/v1/drafts', token)
    r.caso('EXC-F1', 'Ninguna respuesta fue un 500 (excepción no manejada)', '0 errores 5xx',
           200, quinientos == 0, '%d respuestas 5xx' % quinientos)
    r.caso('EXC-F2', 'No se creó ningún slice ni borrador con las solicitudes inválidas', 'sin cambios', 200,
           len(despues_s or []) == len(antes_s or []) and len(despues_d or []) == len(antes_d or []),
           'slices %d→%d, borradores %d→%d' % (len(antes_s or []), len(despues_s or []), len(antes_d or []),
                                              len(despues_d or [])))
    return r.cerrar()


if __name__ == '__main__':
    raise SystemExit(main())

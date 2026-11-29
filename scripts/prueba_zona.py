"""R4-I-04: pide un slice OpenStack de una VM CirrOS en la zona de disponibilidad indicada, por el gateway.

La web solo ofrece zonas con hosts; este script permite además probar el rechazo con una zona sin hosts
(p. ej. --zona zona-vacia): el VM Placement debe responder con el motivo y no se crea nada.
Con una zona válida espera el estado final y muestra servidor y zona de la VM.

Uso (con el túnel a la web abierto; la contraseña se pide por teclado y no se guarda):
    python scripts/prueba_zona.py --usuario prof1 --zona zona-vacia
    python scripts/prueba_zona.py --usuario prof1 --zona zona-b --borrar
"""
import argparse
import getpass
import time
import uuid

from prueba_concurrencia import FINAL, call


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--usuario', required=True)
    parser.add_argument('--zona', required=True)
    parser.add_argument('--curso', default='TEL141')
    parser.add_argument('--gateway', default='http://localhost:18080/api')
    parser.add_argument('--imagen', default='cirros-062')
    parser.add_argument('--borrar', action='store_true', help='borrar el slice al terminar')
    args = parser.parse_args()
    status, data = call(args.gateway, 'POST', '/v1/auth/login',
                        body={'username': args.usuario, 'password': getpass.getpass('Contraseña de %s: ' % args.usuario)})
    if status != 200:
        raise SystemExit('No se pudo iniciar sesión (%s)' % status)
    token = data['access_token']
    spec = {'name': 'zona-%s' % uuid.uuid4().hex[:4], 'provider': 'openstack',
            'networks': [{'name': 'l1', 'cidr': '10.200.1.0/24'}],
            'vms': [{'name': 'vm1', 'image': args.imagen, 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                     'nics': [{'network': 'l1'}]}]}
    status, data = call(args.gateway, 'POST', '/v1/slices', token,
                        {'course_id': args.curso, 'spec': spec, 'zone': args.zona}, uuid.uuid4().hex)
    print('Zona pedida: %s -> HTTP %s' % (args.zona, status))
    print('Respuesta:', data)
    if status != 202:
        return
    sid = data['slice_id']
    while True:
        status, detail = call(args.gateway, 'GET', '/v1/slices/' + sid, token)
        if status == 200 and detail['status'] in FINAL:
            break
        time.sleep(3)
    print('Estado final:', detail['status'],
          ', '.join('%s@%s (zona %s)' % (v['name'], v.get('host'), v.get('zone')) for v in detail.get('vms', [])))
    if args.borrar:
        status, _ = call(args.gateway, 'DELETE', '/v1/slices/' + sid, token, key=uuid.uuid4().hex)
        print('Borrado pedido: HTTP %s' % status)


if __name__ == '__main__':
    main()

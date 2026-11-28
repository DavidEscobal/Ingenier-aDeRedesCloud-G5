"""R1B-I-02: dos o más usuarios crean slices a la vez por el gateway y todos terminan bien.

Cada usuario inicia sesión (la contraseña se pide por teclado y no se guarda) y, en el mismo instante,
pide un slice OpenStack de una VM CirrOS. El script espera a que cada slice llegue a un estado final y
muestra tiempos, servidor elegido por el VM Placement y estado. Con --borrar, los borra al final.

Uso (con el túnel a la web abierto):
    python scripts/prueba_concurrencia.py --usuarios prof1,prof2 --curso TEL141 [--gateway http://localhost:18080/api] [--borrar]
"""
import argparse
import getpass
import json
import threading
import time
import urllib.error
import urllib.request
import uuid

FINAL = {'READY', 'FAILED', 'FAILED_CLEANED', 'ERROR', 'DELETED'}


def call(base, method, path, token=None, body=None, key=None):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if key:
        headers['Idempotency-Key'] = key
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b'null')
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b'null')


def spec(user, image):
    name = 'conc-%s-%s' % (user.lower().replace('_', '-')[:12], uuid.uuid4().hex[:4])
    return {'name': name, 'provider': 'openstack', 'networks': [{'name': 'l1', 'cidr': '10.200.1.0/24'}],
            'vms': [{'name': 'vm1', 'image': image, 'vcpus': 1, 'memory_mb': 512, 'disk_gb': 1,
                     'nics': [{'network': 'l1'}]}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--usuarios', required=True, help='usuarios separados por coma (profesores o admin)')
    parser.add_argument('--curso', default='TEL141')
    parser.add_argument('--gateway', default='http://localhost:18080/api')
    parser.add_argument('--imagen', default='cirros-062')
    parser.add_argument('--borrar', action='store_true', help='borrar los slices al terminar')
    args = parser.parse_args()
    users = [u.strip() for u in args.usuarios.split(',') if u.strip()]
    tokens = {}
    for user in users:
        status, data = call(args.gateway, 'POST', '/v1/auth/login',
                            body={'username': user, 'password': getpass.getpass('Contraseña de %s: ' % user)})
        if status != 200:
            raise SystemExit('No se pudo iniciar sesión como %s (%s)' % (user, status))
        tokens[user] = data['access_token']

    results, start = {}, threading.Barrier(len(users))

    def create(user):
        start.wait()   # todos los pedidos salen a la vez
        t0 = time.time()
        status, data = call(args.gateway, 'POST', '/v1/slices', tokens[user],
                            {'course_id': args.curso, 'spec': spec(user, args.imagen)}, uuid.uuid4().hex)
        results[user] = {'t0': t0, 'accepted': round(time.time() - t0, 2), 'status': status, 'job': data}

    threads = [threading.Thread(target=create, args=(u,)) for u in users]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for user, r in results.items():
        print('%-10s HTTP %s en %.2f s  %s' % (user, r['status'], r['accepted'],
                                                r['job'].get('slice_id') if isinstance(r['job'], dict) else r['job']))

    pending = {u: r['job']['slice_id'] for u, r in results.items() if r['status'] == 202}
    final = {}
    while pending:
        for user, sid in list(pending.items()):
            status, detail = call(args.gateway, 'GET', '/v1/slices/' + sid, tokens[user])
            if status == 200 and detail['status'] in FINAL:
                host = ', '.join('%s@%s' % (vm['name'], vm.get('host')) for vm in detail.get('vms', []))
                final[user] = (detail['status'], round(time.time() - results[user]['t0'], 1), host)
                del pending[user]
        time.sleep(3)
    print()
    for user, (status, seconds, host) in sorted(final.items()):
        print('%-10s %-8s en %5.1f s  %s' % (user, status, seconds, host))
    if args.borrar:
        for user, r in results.items():
            if r['status'] == 202:
                status, _ = call(args.gateway, 'DELETE', '/v1/slices/' + r['job']['slice_id'], tokens[user],
                                 key=uuid.uuid4().hex)
                print('%-10s borrado pedido: HTTP %s' % (user, status))


if __name__ == '__main__':
    main()

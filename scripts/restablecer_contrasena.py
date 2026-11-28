"""El administrador restablece la contraseña de uno o más usuarios por el gateway.

Las contraseñas se piden por teclado (no se muestran ni se guardan). El IAM exige 15 a 128 caracteres y
cierra las sesiones abiertas del usuario.

Uso (con el túnel a la web abierto):
    python scripts/restablecer_contrasena.py prof1 prof2 [--admin admin123] [--gateway http://localhost:18080/api]
"""
import argparse
import getpass
import json
import urllib.error
import urllib.request


def call(base, method, path, token=None, body=None):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if body is not None:
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b'null')
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b'null')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('usuarios', nargs='+')
    parser.add_argument('--admin', default='admin123')
    parser.add_argument('--gateway', default='http://localhost:18080/api')
    args = parser.parse_args()
    status, data = call(args.gateway, 'POST', '/v1/auth/login',
                        body={'username': args.admin, 'password': getpass.getpass('Contraseña de %s: ' % args.admin)})
    if status != 200:
        raise SystemExit('No se pudo iniciar sesión como %s (HTTP %s)' % (args.admin, status))
    token = data['access_token']
    status, users = call(args.gateway, 'GET', '/v1/iam/users', token)
    if status != 200:
        raise SystemExit('No se pudo listar usuarios (HTTP %s)' % status)
    ids = {u['username']: u['id'] for u in users}
    for name in args.usuarios:
        if name not in ids:
            print('%s: no existe' % name)
            continue
        while True:
            new = getpass.getpass('Nueva contraseña de %s (15 a 128 caracteres): ' % name)
            if len(new) < 15:
                print('  Muy corta: mínimo 15 caracteres.')
            elif new != getpass.getpass('Repetir: '):
                print('  No coinciden.')
            else:
                break
        status, data = call(args.gateway, 'POST', '/v1/iam/users/%s/password' % ids[name], token, {'password': new})
        print('%s: %s' % (name, 'contraseña restablecida' if status == 200 else 'error HTTP %s %s' % (status, data)))


if __name__ == '__main__':
    main()

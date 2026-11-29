# MS-29 — Acceso SSH desde fuera a una VM de OpenStack (R5-I-05)

- **Fecha:** 29/11/2026. La prueba de SSH la ejecutó el usuario desde su laptop conectada a la VPN del curso.
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (80a844e). El agente G5 con rol `edge` se instaló en el
  gateway del grupo (`g5-gw`, hostname `gateway`); el usuario lo instaló con sudo.
- **Slice:** `ssh-externo` (2b8be005…), plantilla `templates/os-ssh-externo.topology.json`. Se borró al terminar.

## 1. Qué pide el requisito y cómo se cumple

El enunciado pide acceso desde Internet a las VMs que lo requieran, *equivalente a tener una IP pública*. El
documento de cambios del Ex2 aclara que en el curso «desde el exterior» significa **desde la VPN**: no hay IPs
públicas reales.

Los laboratorios entran al testbed así: el gateway es la única IP visible y cada nodo interno tiene un puerto
(`ssh -p 58xx` en el LAB4). Como alternativa, el LAB6 enseña DNAT en el gateway. G5 usa ese mismo mecanismo para
las VMs:

```
laptop (VPN, 10.8.0.39) ── ssh -p 2200 10.20.11.245 ──► g5-gw (DNAT, solo desde 10.8.0.0/24)
                                                          └──► VM pub 10.60.10.68:22 (por ens5 → headnode)
```

- **Qué VMs se publican:** solo las que tienen salida a Internet y una regla de entrada TCP 22 desde fuera del
  slice. El puerto se elige del rango 2200–2299 y la VM lo conserva al editar el slice.
- **Dónde se aplica:**
  - en el gateway, el reenvío solo acepta los orígenes de la regla;
  - en la VM, su security group solo admite TCP 22 desde la IP interna del gateway.
- **Qué se toca en g5-gw:**
  - solo cadenas iptables propias (`G5EDGE`, `G5EDGE-S`, `G5EDGE-F`), sin reglas DROP;
  - no se modifican la VPN, las rutas ni las reglas existentes; si el gateway no reenvía IPv4, el agente falla en
    lugar de cambiarlo;
  - el platform-manager entra con una llave propia que solo puede ejecutar el agente (`command=` forzado) y solo
    desde g5-app.

## 2. Eventos del slice (UTC)

| Hora | Evento |
|---|---|
| 07:58:28 | `ACCEPTED` |
| 07:58:36 | `OS_INTERNET_CIRCUIT pub: VLAN 700, priv: VLAN 717` |
| 07:58:51 | `OS_PLACED priv@worker2, pub@worker1` · `OS_PARALLEL 2 VMs en 15.0 s` |
| 07:58:52 | `OS_SCOPE lab: worker1+worker2` |
| 07:58:53 | **`SSH pub → 10.20.11.245:2200 (desde 10.8.0.0/24)`** |
| 07:58:53 | `READY` |
| 08:05:59 | `START delete`: el primer paso del borrado cierra el acceso (diario `edge ssh → DELETED`, sin registro en el gateway) |

`priv` también tiene Internet, pero no tiene una regla TCP 22: no aparece en el historial ni se publica.

## 3. Resultado desde la laptop (salida copiada por el usuario)

| Comprobación | Resultado |
|---|---|
| `ssh -p 2200 cirros@10.20.11.245` | Pidió aceptar la llave de la VM y la contraseña, y entró a la shell de `pub`. El primer intento de contraseña falló por un error de tipeo |
| `ip ad` dentro de la VM | `eth0` **10.60.10.68/24** `dynamic` (IP del rango del grupo, entregada por DHCP); `eth1` 169.254.x (enlace interno sin IP, esperado) |
| `ssh -p 2201 cirros@10.20.11.245` | **Connection refused**: ese puerto no está publicado |

## 4. Pruebas automáticas

- `test_ssh_from_outside_is_published_on_the_group_gateway_only_for_vms_that_allow_it` (driver): solo se publica la
  VM que lo pide; al editar, se conserva el puerto existente y se asigna uno nuevo a la VM nueva; con el rango lleno
  se rechaza; al quitar la regla se despublica; al borrar no queda nada reservado.
- `test_edge_forwards_gateway_ports_to_published_vms_in_its_own_chains` (agente): reglas DNAT, MASQUERADE y ACCEPT
  en cadenas propias sin DROP; rechaza puertos fuera del rango, destinos fuera de 10.60.9/10.60.10, puertos de otro
  slice y gateways sin `ip_forward`.

## 5. Pendiente

- **Linux:** todavía no está conectado a esta puerta. Queda para la etapa 2 de Linux (VMs en 10.60.9.0/24).
- **Acceso directo por la IP 10.60.10.x:** depende de que el curso agregue la ruta 10.60.10.0/24 en la VPN (consulta
  al JP). No es necesario para cumplir el requisito.

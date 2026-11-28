# MS-26 — Salida a Internet en OpenStack con el modelo por enlace (R5-I-04)

- **Fecha:** 28/11/2026. Ejecutó el usuario desde la web y la consola de la VM.
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (c568b18 → 132b4d9).
- **Slice:** `reglas-bloqueo` (18cc8762…). VM `d` agregada por **Editar slice** con la casilla «Internet».
- **Salida de la VM:** [`MS-26_d_ip_addr_y_ping.txt`](MS-26_d_ip_addr_y_ping.txt), copiada por el usuario desde la consola.

## 1. Problema encontrado

Con `network_model: per_link`, la NIC de Internet se conectaba directo a la red `external` (flat, physnet0). Desde los
workers esa red sale por la VLAN 901 (`ens3.901` en worker2), pero desde el 22/11 el `br-provider` del headnode, donde
están `external` y su DHCP, cuelga de la VLAN 902 que llega por el puerto `g5ext` de ovs2. Sin respuesta DHCP, la VM
tomaba una dirección link-local 169.254.x.x y no tenía ruta por defecto.

## 2. Solución (c568b18, 134c8ca, 132b4d9)

```
VM ─ worker ─ VLAN de circuito (700–747) ─ ovs2: puerto g5ext ─ VLAN 902 ─ headnode (DHCP, 10.60.10.1) ─ Internet
```

- Cada VM con Internet reserva un circuito libre de su worker (`fabric_leases`) y su propio registro de circuito en
  ovs2 (id nuevo en cada conexión; ovs2 deja una lápida al liberar).
- Su primera NIC va en una red VLAN del circuito con la IP y la MAC reservadas en `external`, de modo que el DHCP del
  headnode la reconoce.
- Al editar, solo se conecta o libera el circuito de la VM agregada o quitada; al quitar una VM se borran también sus
  puertos fuera del diario.

## 3. Eventos de la edición que agregó `d` (UTC)

| Hora | Evento |
|---|---|
| 23:05:26 | `OS_INTERNET external: d` |
| 23:05:28 | `OS_CREATED network c716`, `subnet c716` |
| 23:05:29 | `OS_INTERNET_CIRCUIT d: VLAN 716` (puerto `g5c716` de ovs2 unido al segmento externo 2100) |
| 23:05:32 | `OS_CREATED port d..external` (reserva de IP y MAC en `external`), `port d..inet` |
| 23:05:46 | `OS_PLACED … d@worker2` |
| 23:05:48 | `READY Edición aplicada` |

## 4. Resultado en la VM `d` (CirrOS, worker2)

| Comprobación | Resultado |
|---|---|
| `eth0` (NIC de Internet) | **10.60.10.106/24**, `dynamic` (entregada por DHCP) |
| Ping a 108.177.123.100 (Google) | 3/3 respuestas, ~34 ms |
| `eth1` (enlace interno `link3`) | 169.254.51.9/16: esperado, los enlaces internos no tienen DHCP y su IP se pone a mano |

## 5. Pendiente de registrar

- Salida de `ip route` (debe mostrar `default via 10.60.10.1`) y de `ping google.com` para dejar constancia del DNS en
  esta misma VM. El usuario informó antes (28/11) una prueba de DNS exitosa.

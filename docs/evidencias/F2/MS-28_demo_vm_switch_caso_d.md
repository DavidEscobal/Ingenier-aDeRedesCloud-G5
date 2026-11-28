# MS-28 — Demo: VM switch entre dos extremos en workers distintos (caso D, todo automático)

- **Fecha:** 28/11/2026. Ejecutó el usuario desde la web y las consolas; resultado informado por el usuario.
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (132b4d9).
- **Slice:** `lineal-D-switch-aparte` (829f13af…), plantilla `templates/os-lineal-D-switch-aparte.topology.json`.
  Queda desplegado para la presentación.

```
n1 (worker1) ── l12 ── n2 = switch OVS (worker2) ── l23 ── n3 (worker1)
10.100.10.1            br0: ens4 + ens5                     10.100.10.3
```

## Eventos (UTC)

| Hora | Evento | Qué resuelve |
|---|---|---|
| 23:39:37 | `ACCEPTED` | |
| 23:39:43 | `OS_INTERNET_CIRCUIT n2: VLAN 716` | Internet de n2 por circuito a g5ext (MS-26): cloud-init instala Open vSwitch |
| 23:39:57 | `OS_PLACED n1@worker1, n2@worker2, n3@worker1` | Ubicación del caso D |
| 23:39:57 | `OS_PARALLEL 3 VMs en 14.4 s` | Creación en paralelo (R3-I-04) |
| 23:40:00 | `OS_MAC_ALIAS worker2: 2 MAC de vecinas remotas` | Las tramas de n1 y n3 que reenvía n2 salen de worker2 con alias (MS-23) |
| 23:40:00 | `OS_SCOPE l12: worker1+worker2; l23: worker1+worker2` | Límite de broadcasts por enlace (R5-I-06) |
| 23:40:00 | `READY` | |

## Resultado

Sin pasos manuales en los workers ni en ovs2: n2 arrancó con `br0` (ens4 + ens5) armado por cloud-init, las IPs de los
extremos se pusieron a mano y el ping n1 ↔ n3 respondió en ambos sentidos.

Comparación: el 27/11 el mismo caso solo funcionó con flujos OpenFlow puestos a mano en worker2 (MS-23) y n2 necesitaba
levantar interfaces a mano porque no tenía Internet para instalar Open vSwitch.

## Guion para la presentación

1. Mostrar el historial del slice (tabla de arriba).
2. En n2: `ip -br a` (ens3 con 10.60.10.x; ens4 y ens5 sin IPv4) y `sudo ovs-vsctl show` (br0 con ens4 y ens5).
3. Ping n1 → n3 y n3 → n1.
4. En n2: `sudo ovs-appctl fdb/show br0` (MAC de n1 y n3 aprendidas en puertos distintos).

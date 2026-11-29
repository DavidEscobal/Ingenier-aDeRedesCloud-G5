# MS-32 — Linux: VM switch entre tres servidores con VLAN por enlace (dot1q) y alias de MAC

- **Fecha:** 29/11/2026. Ejecutó el usuario desde la web y las consolas. Los diagnósticos fueron de solo lectura:
  capturas del agente en server1–3; `fdb/show`, `ofproto/trace` y `tcpdump` en ovs1, y `dump-flows` en server3,
  estos últimos ejecutados por el usuario.
- **Despliegue:** g5-app con platform-manager e213f2c; agentes de server1–4 reinstalados por el usuario (03dd67f2).
- **Slice:** `ovs-lineal` (eb74bed5…), plantilla `templates/ovs-lineal-linux.topology.json`.

```
vm1 (server1, CirrOS) ── l12, VLAN 1000 ── vm2 = switch OVS (server2, Ubuntu 20.04) ── l23, VLAN 1001 ── vm3 (server3, CirrOS)
10.100.10.1                                br0: eth1 + eth2 (cloud-init)                                10.100.10.3
entrada: ICMP 10.100.10.0/24                Internet por inet2 (VLAN 1002, server4)                      entrada: ICMP 10.100.10.0/24
```

## 1. Resultado

| Hora (UTC−5) | Evento |
|---|---|
| 11:38:47 | Solicitud aceptada |
| 11:38:54 | `PREPARED server1,server2,server3,server4` |
| 11:39:15 | **`MAC_ALIAS server2: 2 MAC de vecinas remotas`** |
| 11:39:15 | `NETWORK_READY Transporte dot1q y política IPv4 aplicados` |
| 11:39:45 | Listo |

- **Ping vm1 ↔ vm3:** exitoso, informado por el usuario.
- **`ip neigh` en vm3:** muestra la entrada de vm1 como `REACHABLE`.
- Sin pasos manuales en los servidores ni en ovs1: el slice se creó, se probó y se borra desde la web.

## 2. Problemas encontrados y corregidos en el camino

| # | Síntoma | Causa | Corrección |
|---|---|---|---|
| 1 | `RETRY server4/gateway_data: Falta la MAC de datos de server4` | Se exigía que server4 sacara Internet por su enlace de datos. En el VNRT el router a Internet es el gateway por MPLink1, como el headnode de OpenStack por MPLink2 | d38811b: sin `data_mac`, se usa la puerta normal |
| 2 | vm2 reenviaba ARP pero no ICMP | Las NIC de enlace de la VM switch pasaban por su filtro de reglas | 9950ff0: no se filtran, como el puerto sin port security en OpenStack |
| 3 | La respuesta de vm3 salía de ovs1 por `ens5` y nunca llegaba a server2 | Caso D: la MAC de vm1 entra y vuelve a salir por el mismo enlace server2↔ovs1 (VLAN 1000 y 1001). El enlace virtual del laboratorio la descarta | e213f2c: alias de MAC en el `br-int` de server2 |
| 4 | Con el alias, el ping llegaba a server3 pero vm3 no respondía | Ese slice se creó sin las reglas de la plantilla: vm3 tenía la entrada bloqueada (`dump-flows`: 140 paquetes en el `drop` de la tabla 1) | Recrear el slice con la plantilla del repo |

### Diagnóstico del punto 3

Todo con comandos de solo lectura:
1. **Captura del agente en server3:** la respuesta ARP de vm3 sale de server3. **Captura en server2:** nunca llega.
2. **ovs1:** `fdb/show` y `ofproto/trace` confirman que reenvía la respuesta por el puerto 2 (`ens5`, hacia server2).
   `tcpdump -i ens5 ether src <MAC de vm3>` muestra la respuesta saliendo de ovs1.
3. **Prueba descartada:** limitar las VLAN de los puertos de ovs1 a mano (cambio temporal, revertido) no lo resolvió.

## 3. Cómo funciona el alias en Linux

- El driver calcula qué MAC necesitan alias: las vecinas de la VM switch que están en otros servidores (aquí vm1 y
  vm3). Se las pide al agente del servidor de la VM switch.
- En el `br-int` de ese servidor, los flujos con la cookie del slice hacen esto:
  - **al salir** por la NIC de datos, cambian la MAC de origen (y la del ARP) por un alias con primer byte `06`;
  - **al volver**, restauran el destino;
  - la MAC real que llega de fuera no se toca.
  - Después de cada cambio, la conmutación es NORMAL.
- **Comprobado en server2:** `br-int` aprendió a vm1 como `06:…` en la VLAN 1001 y a vm3 como `06:…` en la VLAN 1000.
- Al borrar el slice, el agente quita esos flujos.

## 4. Pruebas automáticas

- `test_linux_switch_vm_gets_mac_alias_for_remote_neighbors_on_its_server`: plan del alias, flujos del `br-int` y
  limpieza al borrar.
- `test_dot1q_rules_become_a_two_port_filter_bridge_per_tap`: TAP filtrado en `inspect` y NIC de la VM switch sin
  filtro.
- `test_filtered_slice_with_internet_uses_data_egress_only_when_server4_has_one`: elección de la puerta.

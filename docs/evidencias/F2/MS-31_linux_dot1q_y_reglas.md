# MS-31 — Linux: VLAN por enlace (dot1q) y reglas de seguridad entre servidores (R5-I-01, R5-I-02)

- **Fecha:** 29/11/2026. Ejecutó el usuario desde la web y las consolas de las VMs.
- **Despliegue:**
  - **g5-app:** inventario Linux corregido, con respaldo `cluster.json.bak-antes-linux-dot1q`: datos `ens3`,
    gestión `ens4` y transporte `dot1q`.
  - **server1–4:** agentes reinstalados por el usuario con su sudo, desde los instaladores de
    `scripts/linux_agent_bundle.py`. El agente es el del commit e76b886.
- **Slice:** `linux-reglas-dot1q` (7d6dd132…), plantilla `templates/linux-reglas-dot1q.topology.json`.

## 1. Antes de la prueba

- **server1–4:** `ens4` tiene la gestión (192.168.201.x y ruta por defecto); `ens3` es el enlace a ovs1 y está en
  `br-int`. El inventario los tenía cruzados, y por eso fallaba `doctor`. Después de la corrección, `doctor` da
  `ok` en los cuatro (OVS 2.13.8).
- **ovs1** (salida de `ovs-vsctl` copiada por el usuario): los puertos hacia server1–4 (`ens4`–`ens7`), hacia el
  gateway (`ens9`) y hacia MPLink1 (`ens8`) son troncales de todas las VLAN, con un único flujo `NORMAL`. Las VLAN de
  los enlaces pasan sin cambiar ovs1.

## 2. Topología y resultado

```
a (server1) ── enlace lab, VLAN 1000 ── br-int ─ ovs1 ─ br-int ── b (server2)
10.100.10.1/24                                                   10.100.10.2/24
entrada: ICMP desde 10.100.10.0/24                               entrada: solo TCP 22
```

| Hora (UTC−5) | Evento |
|---|---|
| 10:18:42 | Solicitud aceptada |
| 10:18:47 | `PREPARED server1,server2,server4` |
| 10:18:56 | `NETWORK_READY Transporte dot1q y política IPv4 aplicados` |
| 10:19:24 | Listo |

| Prueba | Resultado | Qué demuestra |
|---|---|---|
| `ping 10.100.10.1` desde b | **Responde** | La VLAN 1000 del enlace cruza ovs1 entre servidores distintos, sin túneles (R5-I-01). Las respuestas vuelven porque las reglas tienen estado |
| `ping 10.100.10.2` desde a | **No responde** | b solo acepta TCP 22: su regla bloquea el ICMP entrante (R5-I-02) |

## 3. Cómo se aplican las reglas en Linux

Cada NIC con reglas pasa por un bridge OVS de dos puertos propio, entre su TAP y el bridge del slice. Ese bridge
tiene los flujos de `traffic_rules.circuit_flows`: los mismos que se usaban en el OVS central, aplicados ahora en el
servidor de la VM. Cada TAP tiene una zona conntrack propia para admitir las respuestas.

## 4. Error encontrado y corregido

El primer intento (10:13) terminó en «Estado real inconsistente en server1» y el slice se limpió. La causa fue el
chequeo final del agente (`inspect`): buscaba el TAP directamente en el bridge del slice, pero con dot1q y reglas el
TAP cuelga del bridge de reglas. Se corrigió en e76b886, con una prueba unitaria. Los agentes se reinstalaron y el
segundo intento terminó en Listo.

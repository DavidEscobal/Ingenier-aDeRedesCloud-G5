# MS-34 — Regresión: VM1–VM2–VM3 con VM2 switch y SSH desde fuera, en Linux y en OpenStack

- **Fecha:** 29/11/2026. Ejecutó el usuario desde la web, las consolas y su laptop conectada a la VPN.
- **Objetivo:** comprobar que la configuración final de ambos clústeres sigue funcionando junta: VM switch, alias de
  MAC, límite de broadcasts, salida a Internet y SSH desde fuera por el gateway del grupo.
- **Despliegue final en g5-app:** platform-manager 1cf1563 y topology-manager c95784e.

## 1. Linux: `linux-switch-ssh` (29eb7128…), plantilla `templates/linux-switch-ssh.topology.json`

```
vm1 (server2) ── l12, VLAN 1000 ── vm2 = switch OVS, Ubuntu (server4) ── l23, VLAN 1001 ── vm3 (server3)
puerta del slice: server1 (Internet de vm2 por inet2, VLAN 1002)
```

| Hora (UTC−5) | Evento |
|---|---|
| 13:21:09 | `PREPARED server1,server2,server3,server4` |
| 13:21:32 | `MAC_ALIAS server4: 2 MAC de vecinas remotas` |
| 13:21:34 | `SCOPE l12 (VLAN 1000): server2+server4; l23 (VLAN 1001): server3+server4; inet2 (VLAN 1002): server1+server4` |
| 13:21:35 | `SSH vm2 → 10.20.11.245:2200 (desde 10.8.0.0/24)` |
| 13:22:06 | Listo |

**Resultado (usuario):**
- en vm2, `ovs-vsctl show` muestra `br0` con sus dos puertos;
- el ping entre vm1 y vm3 responde;
- `ssh -p 2200 ubuntu@10.20.11.245` entró a vm2.

## 2. OpenStack: `lineal-switch-ssh` (abe4aa51…), plantilla `templates/os-lineal-switch-ssh.topology.json`

```
n1 (worker1) ── l12 ── n2 = switch OVS, Ubuntu (worker2) ── l23 ── n3 (worker1)      caso D
```

| Hora (UTC−5) | Evento |
|---|---|
| 13:55:17 | `OS_INTERNET_CIRCUIT n2: VLAN 716` |
| 13:55:34 | `OS_PLACED n1@worker1, n2@worker2, n3@worker1` · `OS_PARALLEL 3 VMs en 17.6 s` |
| 13:55:37 | `OS_MAC_ALIAS worker2: 2 MAC de vecinas remotas` |
| 13:55:37 | `OS_SCOPE l12: worker1+worker2; l23: worker1+worker2` |
| 13:55:38 | `SSH n2 → 10.20.11.245:2201 (desde 10.8.0.0/24)` · Listo |

**Resultado (usuario):**
- n2 recibe `default via 10.60.10.1` sin pasos manuales y tiene Internet;
- en n2, `ovs-vsctl show` muestra `br0`;
- el ping entre n1 y n3 responde;
- el SSH a n2 por `10.20.11.245:2201` funciona.

## 3. Problemas encontrados en la regresión y su corrección

| # | Síntoma | Causa | Corrección |
|---|---|---|---|
| 1 | En la VM switch, `ovs-vsctl` daba «command not found», y no había reglas | El topology-manager de g5-app se reconstruyó (12:51) copiando solo `model.py`; el resto del código era del 21/11 y su compilador descartaba `ovs_bridge` y las reglas | c95784e y despliegue del servicio completo desde el repo |
| 2 | SSH a n2 con timeout; n2 sin Internet | La red del circuito de Internet no tiene gateway. En Ubuntu, la configuración DHCP quedaba escrita pero no aplicada (IP fija, MTU 1500, sin `default via`). Ya pasaba en MS-28 | 1cf1563: la NIC de Internet lleva una ruta por defecto explícita y se aplica al arrancar |
| 3 | Aviso «REMOTE HOST IDENTIFICATION HAS CHANGED» | Cada slice nuevo crea otra VM con otra llave en el mismo puerto | `ssh-keygen -R "[10.20.11.245]:22xx"` (esperado) |

**Regla que quedó** (ESTADO_PROYECTO.md): desplegar siempre un servicio completo desde el repo, nunca un solo archivo.

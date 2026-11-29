# MS-33 — Linux: SSH desde fuera (R5-I-05), límite de broadcasts en ovs1 (R5-I-06) y zona (R4-I-04)

- **Fecha:** 29/11/2026. Ejecutó el usuario desde la web y desde su laptop conectada a la VPN.
- **Despliegue:**
  - **g5-app:** platform-manager a8662d8. `cluster.json` tiene la zona `zona-b` en server2 y server3 (respaldo
    `cluster.json.bak-antes-zona-linux`) y la sección `linux_switch` para ovs1 (respaldo
    `cluster.json.bak-antes-linux-switch`).
  - **Agentes:** server1–4, gateway (rol `edge`, ahora también con destino server4) y ovs1 (rol `switch`, nuevo).
    Todos los instaló el usuario con su sudo.
- **Slice:** `linux-ssh-zona` (493d6d5f…), plantilla `templates/linux-ssh-zona.topology.json`, creado eligiendo la
  zona **`zona-b`**.

## 1. Historial (UTC−5)

| Hora | Evento | Requisito |
|---|---|---|
| 12:04:28 | Solicitud aceptada | |
| 12:04:32 | `PREPARED server2,server4`: pub y priv quedaron en server2; ninguna en server1 | **R4-I-04** |
| 12:04:44 | `SCOPE lab (VLAN 1000): local; inet1 (VLAN 1001): server2+server4` | **R5-I-06** |
| 12:04:45 | `SSH pub → 10.20.11.245:2200 (desde 10.8.0.0/24)` | **R5-I-05** |
| 12:04:45 | `NETWORK_READY Transporte dot1q y política IPv4 aplicados` | |
| 12:05:25 | Listo | |

## 2. R4-I-04: zona elegida por el usuario

- `zona-b` agrupa server2 y server3; server1 queda en la zona `linux`.
- El VM Placement solo consideró los servidores de la zona, y las dos VMs quedaron en server2: el algoritmo llena
  primero un servidor antes de abrir otro.
- server4 es la puerta de los slices (Internet y SSH) y no aloja VMs, así que no entra en la zona. El guion del Ex2
  pide «servers 2–4»: queda como consulta al JP.

## 3. R5-I-06: límite de broadcasts

Por cada slice, el agente de ovs1 quita de cada puerto las VLAN que ese servidor no usa. El agente de cada servidor
hace lo mismo con su uplink, para los enlaces que no salen de él.

- **`lab` (VLAN 1000):** sus dos VMs están en server2, así que el enlace es local. No sale del `br-int` de server2 y
  ningún puerto de ovs1 lo transporta.
- **`inet1` (VLAN 1001, Internet de pub):** solo llega a los puertos de ovs1 hacia server2 y server4.
- **MPLink1 (`ens8`) y gateway (`ens9`):** no transportan ninguna VLAN de slices. Antes ovs1 inundaba todas las VLAN
  por todos sus puertos, incluida la red de gestión (hallazgo de MS-31).
- **Al borrar el slice:** ovs1 y los servidores recuperan las VLAN que el slice les quitó (`vlan_unscope`).

## 4. R5-I-05: SSH desde fuera

```
laptop (VPN 10.8.0.x) ─ ssh -p 2200 10.20.11.245 ─► gateway (DNAT, solo 10.8.0.0/24, sin enmascarar)
                       ─► server4 192.168.201.4:<puerto> (DNAT del slice, vuelve a filtrar por origen) ─► pub:22
```

- **Resultado (usuario):** `ssh -p 2200 cirros@10.20.11.245` entró a la shell de pub.
- **Aviso esperado de SSH al conectar:** el puerto 2200 lo había usado antes la VM de OpenStack de MS-29, así que su
  llave de host era otra. Se borró la entrada vieja con `ssh-keygen -R "[10.20.11.245]:2200"` y se aceptó la nueva.
- priv no tiene una regla TCP 22, así que no se publica.

## 5. Pruebas automáticas

- `test_linux_dot1q_scopes_ovs1_and_publishes_ssh_on_the_group_gateway`: VLAN que se quitan de cada puerto de ovs1 y
  de cada uplink, reenvío sin enmascarar hacia server4, y que al borrar se cierren el acceso y el ámbito y se liberen
  los puertos.
- `test_edge_forwards_gateway_ports_to_published_vms_in_its_own_chains`: reenvío sin enmascarar y puertos de ámbito de
  ovs1.

## 6. Segunda versión: server1 cabecera y server2–4 con VMs (guion del Ex2, paso 2)

El guion pide *«Definir un availability zone que agrupe a los servers [2-4], es decir, excluyendo al server 1 (que
podría estar siendo usado como HeadNode o no)»*. Para cumplirlo al pie de la letra se cambiaron los roles en el
inventario de g5-app, con respaldo `cluster.json.bak-antes-server1-cabecera`:

| | Antes | Ahora |
|---|---|---|
| Puerta de los slices (NAT, DHCP, SSH desde fuera) | server4 | **server1** (192.168.201.1; el usuario instaló `dnsmasq-base`) |
| Servidores que alojan VMs | server1–3 | **server2–4** (server4: 4 vCPU, 7 GB, 5 GB) |
| `zona-b` | server2, server3 | **server2, server3, server4** |

El gateway reenvía ahora a server1 (`targets` del agente `edge`).

### Resultado: slice `linux-ssh-zona` (534daa66…), zona `zona-b`

| Hora (UTC−5) | Evento |
|---|---|
| 12:39:58 | `PREPARED server1,server4`: pub y priv en server4; server1 solo como puerta |
| 12:40:09 | `SCOPE lab (VLAN 1000): local; inet1 (VLAN 1001): server1+server4` |
| 12:40:10 | `SSH pub → 10.20.11.245:2200 (desde 10.8.0.0/24)` |
| 12:40:46 | Listo |

- **Resultado (usuario):** `ssh -p 2200 cirros@10.20.11.245` entró a pub.
- **Aviso de llave cambiada:** cada slice nuevo crea otra VM pub con otra llave en el mismo puerto. Se borra la
  entrada vieja con `ssh-keygen -R "[10.20.11.245]:2200"`.

### Problemas del cambio y su corrección

| Síntoma | Causa | Corrección |
|---|---|---|
| Timeout de SSH | server1 tenía `ip_forward = 0`. El agente solo lo activaba en `bootstrap`, y server1 nunca se había preparado como puerta | 538b541: el agente lo activa cada vez que arma la puerta de un slice |
| «El motor de despliegue no está disponible» (503) | Esa misma corrección agregó un aviso en `doctor`, y el chequeo previo rechazaba la creación antes de armar la puerta | deac122: se quitó el aviso de `doctor` |

## 7. Nota

Activar `linux_switch` en g5-app y fijar la llave de host de ovs1 (respaldo `known_hosts.bak-antes-ovs1`) no lo hizo
esta sesión. Se hizo entre las 11:49 y las 11:58, con los valores del diseño, y el evento `SCOPE` confirma que el
orquestador comanda ovs1.

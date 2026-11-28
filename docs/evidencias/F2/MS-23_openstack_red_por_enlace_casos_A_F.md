# MS-23 — OpenStack: una red por enlace, límite de broadcasts y VM switch (casos A–F)

- **Fecha:** 27/11/2026. Despliegues y cambios remotos autorizados por el usuario.
- **Rama:** `os-red-por-enlace` (55318b1 … e22053c). `fase2` no se modificó.
- **Pruebas automáticas:** 166 aprobadas (`PYTHONPATH=tools/winshim python -m unittest discover -s tests`).
- **Resultados de ping:** ejecutados e informados por el operador desde las consolas de las VMs.

## 1. Problema de partida

En el modelo anterior, cada NIC tenía su circuito VLAN en ovs2. El ping VM–VM funcionaba. El ping a través de una
VM switch (Ubuntu con OVS, enlaces sin IP) fallaba cuando las VMs estaban en workers distintos.

**Causa observada con capturas.** Los enlaces VNRT entre los workers y ovs2 aprenden MAC sin separar VLAN. Si una
trama de una VM vuelve a pasar por un enlace por el que ya entró su MAC, ese enlace la descarta. Las tramas salían
por `ens3` del worker y no llegaban a `ens5` de ovs2.

## 2. Solución aplicada (sin túneles, EX2-R5-I-01)

| Pieza | Qué hace | Commit | Requisito |
|---|---|---|---|
| `network_model: per_link` | Una red Neutron provider (VLAN de `physnet1`) por enlace de la topología, como en LAB5. Dos VMs del mismo enlace en un worker se conmutan en su `br-int`. Las reglas de cada VM pasan a un security group. | 55318b1 | R5, EX2-R5-I-01 |
| `broadcast_scope` | Al desplegar, el orquestador calcula en qué workers está cada enlace. La VLAN de un enlace solo se deja en los puertos de ovs2 y en los uplinks (`ens3` en `br-vlan`) de los workers que la usan. Al borrar se devuelven. | 0736add, f898945 | **EX2-R5-I-06** (switch configurado dinámicamente para limitar broadcasts) |
| Alias de MAC (`mac_alias`) | Si la VM switch tiene vecinas en otro worker, el agente del worker de la VM switch instala flujos OpenFlow en `br-vlan`. Las MAC de esas vecinas salen con el primer byte `06` (también dentro del ARP) y se restauran al volver. Los flujos llevan la cookie del slice y se quitan al borrar. | 4e6c1d3 | R5 (VLAN + OpenFlow) |

El agente G5 se instaló en worker1–3 con el rol `compute`. Solo modifica la lista de VLAN del uplink y los flujos
con la cookie del slice. Neutron sigue administrando los bridges.

## 3. Resultados

Plantillas en `templates/`. En los casos lineales, `n2` es la VM switch (`br0` con `ens4` y `ens5`). `n1` y `n3`
reciben IPs a mano (10.100.10.1 y .3).

| Caso | Plantilla | Ubicación | Qué lo resuelve | Resultado |
|---|---|---|---|---|
| E | `os-par-E-mismo-worker` | a, b en worker1 | Red por enlace | Ping exitoso |
| F | `os-par-F-workers-distintos` | a en worker1, b en worker2 | Red por enlace | Ping exitoso |
| A | `os-lineal-A-todo-worker1` | n1, n2, n3 en worker1 | Red por enlace | Ping exitoso |
| A2 | `os-lineal-A2-todo-worker2` | n1, n2, n3 en worker2 | Red por enlace | Ping exitoso |
| B | `os-lineal-B-n3-remota` | n1, n2 en worker1; n3 en worker2 | Límite de broadcasts | Ping exitoso n3→n1 y n1→n3 |
| C | `os-lineal-C-n1-remota` | n1 en worker1; n2, n3 en worker2 | Límite de broadcasts | Ping exitoso |
| D | `os-lineal-D-switch-aparte` | n1, n3 en worker1; n2 en worker2 | Alias de MAC | Ping exitoso n1↔n3 |

**Detalle por caso:**

- **B, antes del límite.** Fallaba si n3 hablaba primero. El broadcast del enlace n1–n2, que solo existe en
  worker1, salía igual por su uplink y confundía el aprendizaje de MAC. Un flujo manual que descartaba esa VLAN en
  `br-vlan` de worker1 lo corrigió. Esa observación llevó a implementar `broadcast_scope`. Con el límite
  automático, el evento `OS_SCOPE` registró el enlace n1–n2 solo en worker1 y el enlace n2–n3 en worker1 y worker2.
- **D, prueba manual.** Antes de automatizar, se instalaron a mano 8 flujos en worker2 (cookie `0x5a5b`) con las MAC
  de n1 y n3. El ping funcionó.
- **D, automático.** Con el orquestador, el evento `OS_MAC_ALIAS` informó «worker2: 2 MAC de vecinas remotas» y el
  ping n1↔n3 funcionó sin pasos manuales. Al borrar el slice,
  `sudo ovs-ofctl dump-flows br-vlan | grep -c "06:"` en worker2 devolvió `0`.

## 4. Estado del despliegue en `app`

- El `cluster.json` de la plataforma tiene `openstack.network_model: per_link`, `broadcast_scope: true` y los
  computes worker1–3. Hay respaldos `cluster.json.bak-antes-per-link` y `.bak-antes-broadcast-scope`.
- El código de la rama se copió al contenedor `platform-manager` con `docker cp`. Es **temporal**: reconstruir la
  imagen desde `fase2` lo revierte hasta fusionar esta rama. Los respaldos del código anterior están en
  `/tmp/g5code-respaldo/`, `/tmp/g5-driver-fase2-respaldo.py` y `/tmp/g5code-respaldo-antes-alias/`.

## 5. Límites conocidos

- Si se reinicia `neutron-openvswitch-agent` en un worker, puede borrar los flujos de alias porque no reconoce su
  cookie. En ese caso hay que volver a desplegar el slice. No se probó.
- El alias cubre las vecinas directas de la VM switch. No se probaron cadenas de varias VM switch en workers
  distintos.
- Linux usa el transporte `dot1q` (VLAN 802.1Q por enlace, como en LAB3, commit b3b0daa). Está implementado y
  probado solo con pruebas automáticas; **no se ha desplegado** en el clúster.

## 6. Contradicciones entre documentos

1. **Self-service en OpenStack.** `Arquitectura_md/G5_Documentacion_Ex1_Fase2_DETALLADA_Claude.md` (líneas 530, 591
   y 1257) dice que OpenStack requiere redes self-service. La rúbrica `EX2-R5-I-01` y el requisito R5 piden redes
   provider (VLAN) y **no** self-service. Se siguió la rúbrica.
2. **VXLAN en Linux.** `g5/drivers/linux.py` admite `transport: vxlan`. `EX2-R5-I-01` prohíbe túneles en el Linux
   cluster. Debe usarse `qinq` o `dot1q`; `vxlan` queda solo como prueba de diagnóstico.
3. **Disco para cuatro VMs en un compute.** `docs/consultas/CONSULTA_JP_switch_fisico_y_VXLAN.md` (línea 105) dice
   que se necesitan ≥ 12 GB. `docs/consultas/EX2_anexo_capacidad_y_vm_switch.md` (línea 134) dice 16 GB para el
   mismo caso.
4. **D «sin solución sin túneles».** Las consultas a JP y el estado del 21/11 suponían que la VM switch entre
   servidores requería VXLAN o cambios en el switch del laboratorio. Este documento lo reemplaza para OpenStack: se
   resolvió con VLAN, límite de broadcasts y OpenFlow.

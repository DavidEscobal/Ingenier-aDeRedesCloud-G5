# ESTADO DEL PROYECTO — PUCP Private Cloud Orchestrator G5

> **Leer primero en cada sesión nueva.** Última actualización del 2026-11-29.

## 2026-11-29 (noche) — Regresión del topology-manager corregida

- **Síntoma:** en la VM switch Linux, `ovs-vsctl` daba «command not found». Los slices llegaban sin
  `ovs_bridge` y sin reglas.
- **Causa:** a las 12:51 el topology-manager de g5-app se reconstruyó copiando solo el `model.py` nuevo (servidores
  Linux válidos: server2–4). El resto del código era del 21/11 y su compilador descartaba las reglas y la VM switch.
- **Corrección:** se desplegó el topology-manager completo desde el repo (c95784e). Respaldo:
  `~/g5-app-respaldo-topology-antes-c95784e.tgz`.
- **Verificado:** regresión completa en Linux y OpenStack, con VM switch, ping y SSH desde fuera
  ([MS-34](docs/evidencias/F2/MS-34_regresion_vm_switch_ssh_linux_openstack.md)). En OpenStack hizo falta además 1cf1563
  (ruta por defecto explícita en la NIC de Internet de Ubuntu).
- **Regla:** desplegar siempre un servicio completo desde el repo, nunca un solo archivo.

## 2026-11-29 (tarde) — Linux etapa 1: dot1q, reglas y VM switch

- **Inventario Linux en g5-app** (respaldo `cluster.json.bak-antes-linux-dot1q`): datos `ens3`, gestión `ens4`,
  transporte `dot1q`. Por ahora la salida externa de server4 es `ens4`.
- **Agentes de server1–4:** se reinstalan desde `scripts/linux_agent_bundle.py`; el usuario ejecuta `install.sh`
  con sudo.
- **Evidencia:**
  - [MS-31](docs/evidencias/F2/MS-31_linux_dot1q_y_reglas.md): VLAN por enlace y reglas entre servidores.
  - [MS-32](docs/evidencias/F2/MS-32_linux_vm_switch_dot1q.md): VM switch en tres servidores, con alias de MAC en
    server2.
- **Hallazgo:**
  - En el gateway, 172.31.255.6 (`ens6`) es la gestión de ovs1, y 172.31.255.2 (`ens7`) la de ovs2.
  - La salida a Internet de Linux va por MPLink1 hacia el gateway, que hace NAT por `ens3`. La etapa 2 **no** debe
    usar 172.31.255.4/30.
- **Cerrado después** ([MS-33](docs/evidencias/F2/MS-33_linux_ssh_zona_broadcast.md)):
  - SSH desde fuera: 10.20.11.245:22xx → server4 → VM;
  - límite de broadcasts con el agente de ovs1 (`linux_switch`) y los uplinks;
  - zona `zona-b`.
- **Roles según el guion** (MS-33 §6): server1 es la puerta de los slices (NAT, DHCP, SSH) y server2–4 alojan VMs,
  todos en `zona-b`. Respaldo: `cluster.json.bak-antes-server1-cabecera`.

## 2026-11-29 — Acceso SSH desde fuera en OpenStack (R5-I-05)

- **Resultado.** Una VM con Internet y una regla de entrada TCP 22 desde fuera del slice queda accesible en
  `10.20.11.245:22xx`, como el acceso del LAB4 y el DNAT del LAB6. Prueba desde la laptop por la VPN: entra al
  puerto 2200 y rechaza el 2201. Evidencia: [MS-29](docs/evidencias/F2/MS-29_acceso_ssh_desde_fuera_openstack.md).
- **Despliegue.**
  - **g5-app:** corre 80a844e (imágenes reconstruidas). Respaldos: `~/g5-app-respaldo-antes-80a844e.tgz` y
    `cluster.json.bak-antes-edge`. La sección `edge` de `cluster.json` usa la llave `ssh/id_ed25519_edge`.
  - **g5-gw:** agente con rol `edge`. Respaldos: `~/iptables-antes-edge.rules` y
    `~/.ssh/authorized_keys.bak-antes-edge`. La llave del agente solo puede ejecutarlo (`command=` forzado) y solo
    desde 10.20.11.248.
- **Pendiente.** Conectar Linux a la misma puerta en la etapa 2. Los commits todavía no se suben a GitHub.

## 2026-11-27 — OpenStack: casos A–F con ping exitoso (rama `os-red-por-enlace`)

- **Resultado.** En OpenStack, la VM switch funciona en todas las ubicaciones probadas: mismo worker, workers
  distintos y la VM switch sola en otro worker. Se usan VLAN por enlace, límite de broadcasts (EX2-R5-I-06) y alias
  de MAC por OpenFlow, sin túneles. Evidencia: [MS-23](docs/evidencias/F2/MS-23_openstack_red_por_enlace_casos_A_F.md).
- **Dónde está el código.** En la rama `os-red-por-enlace`, ya subida a GitHub; `fase2` no cambió. En `app` se
  copió con `docker cp` y es temporal hasta fusionar la rama y reconstruir la imagen.
- **Agentes.** worker1–3 tienen el agente G5 (rol `compute`); ovs2 tiene el agente actualizado. Los instaladores
  se generan con `python scripts/os_compute_agent_bundle.py DESTINO`.

### Próxima sesión

1. Linux con `transport: dot1q`, que sigue sin probarse en el clúster. Antes hay que corregir el inventario: en
   server1–4 la gestión real está en `ens4` y los datos en `ens3`. Se necesitan `sudo ovs-vsctl show` en ovs1 y
   la autorización para cambiar el inventario.
2. Corregir `host` en el `node.json` de worker1–3 con su IP de gestión real. El aviso de `doctor` es cosmético.
3. Decidir con el equipo el PR de `os-red-por-enlace` a `fase2` y reconstruir la imagen de `platform-manager`.
4. Resolver las contradicciones de documentos listadas en MS-23 §6.

## 2026-11-22 — Reanudación del laboratorio VNRT (prioridad EX2: OpenStack)

### Linux tras el cambio de interfaces

| Nodo | Estado y evidencia |
|---|---|
| `server1` | Verificado por consola. La IP `192.168.201.1/24` y la ruta por defecto vía `192.168.201.10` quedaron en `ens4` hacia MPLink1. El único puerto de `br-int` es `ens3` hacia `ovs1`. El gateway recibió los tres ecos y aprendió la MAC de `ens4`. El temporizador de reversión quedó inactivo. |
| `server2`, `server3` | El operador informó que terminó el cambio equivalente, conservando las IP de gestión `.2` y `.3`. En `server2` el primer intento se detuvo antes de modificar la red. El procedimiento corregido conserva tanto el modo VLAN implícito como el modo trunk explícito. Queda por archivar la salida final de estos dos nodos. |
| `server4` | El operador informó que terminó el cambio base de la cabecera Linux, con gestión `.4` en `ens4` y `ens3` hacia `ovs1`. Antes del cambio, la lista de namespaces estaba vacía y la consulta de NAT no devolvió reglas coincidentes. La salida a Internet de los slices sigue pendiente. |

Cada servidor conserva una copia de Netplan y del estado previo de OVS en su directorio local `/root/g5-before-fabric-server*-*`. Las MAC y los enlaces de VNRT se conservaron. La conectividad de gestión comprueba el cambio de interfaces. La aceptación del plano de datos requiere capturas con VMs de un slice nuevo.

### Punto exacto para retomar Linux

1. **Primer paso pendiente en `app`.** Crear una copia privada de `~/g5-app/deploy/platform-config/cluster.json` y consultar `svid_range`, `transit_pool`, `management_networks`, los campos externos de `gateway` y los circuitos Linux. El operador confirmó que esta etapa y las siguientes del procedimiento Linux siguen sin ejecutar. El último inventario observado en `/run/g5/cluster.json` carecía de circuitos centrales para ambos proveedores y asignaba la NAT de `server4` a `ens3` con la IP de gestión `192.168.201.4`.
2. Revisar las reglas de enrutamiento de `server4`, el reenvío y la NAT de `gateway`, y los puertos de `ovs1`. La propuesta, pendiente de reserva, usa VLAN 4000–4063 para circuitos y 4064 para la salida de `server4` por `ovs1` (puertos `ens7` y `ens9`). Se propuso `172.31.254.0/30` con `.1` en el gateway y `.2` en un puerto interno OVS de `server4`. Comprobar solapamientos y rutas de ida y retorno antes de aplicarla. Mantener la ruta de gestión por MPLink1.
3. Completar el acceso de servicio a los switches. Desde `platform-manager` respondieron los puertos reenviados 5815 y 5825, y falló el acceso directo a las IP de gestión. Ambos switches presentaron la misma clave de host ED25519. El operador informó que instaló la clave pública del servicio. Falta verificar la identidad de cada destino y ejecutar `doctor` desde el servicio con confianza SSH persistente. Ajustar el inventario a la interfaz que realmente tiene la IP de gestión del switch.
4. Integrar el inventario aprobado, instalar o actualizar agentes, revisar `circuit_plan` antes de `bootstrap` y probar la salida de un slice por `ovs1` antes de reanudar altas Linux.

### OpenStack — listo para pruebas funcionales en VNRT

- **Aplicación.** En `app` el operador obtuvo `PROMOTED: platform-manager healthy; mounted inventory and ovs2 verified`. El servicio usa la imagen candidata construida desde `651544e`, el inventario montado para `ovs2` y la confianza SSH persistente. Antes y después de recrear el contenedor, el plan del switch estaba vacío. Se guardaron el inventario anterior, la referencia de la imagen y una copia SQLite en el respaldo privado de promoción. Para reconstruir la imagen en el servidor, sincronizar primero las fuentes con `fase2`.
- **Neutron y fabric.** Se verificaron los siete agentes activos y el rango automático `physnet1:11:699,physnet1:748:900`. El agente G5 de ovs2 respondió a `doctor` desde platform-manager. Los 48 circuitos de NIC usan las VLAN 700–747. En g5-l2 se verificaron 49 puertos, incluido g5ext con etiqueta lógica 2100 y transporte 902 hacia headnode. El operador informó haber terminado el corte de br-provider a ens3.902. Queda por archivar la captura de ese corte.
- **Alcance comprobado.** La promoción comprueba salud, inventario y acceso administrativo al switch. Sigue pendiente desplegar desde la aplicación un slice nuevo, configurar el puente dentro de su VM y capturar el tráfico de invitados con colocación en el mismo worker y entre workers distintos. La topología y los nombres de VMs los elige el evaluador. Las pruebas de CI incluyen un puente OVS de tres puertos simulado en un compute.
- **Internet.** La última consulta en headnode para paquetes de 10.60.10.0/24 hacia Internet eligió ens4 hacia 192.168.202.10 por MPLink2. El cambio de carrier a 902 cubre el tramo hacia el switch. Queda pendiente corregir o verificar el tramo enrutado si EX2 exige excluir tráfico de invitados de MPLink2 en todo el recorrido. También faltan pruebas de DHCP selectivo, retorno, DNS y acceso desde fuera en el despliegue promovido.
- **Reproducción administrativa.** En el checkout, `python scripts/vnrt_ovs2_app.py write-fragment ovs2-app-fragment.json` reconstruye el fragmento público de circuitos con las asignaciones verificadas. El helper de app espera el fragmento junto a su archivo; `plan` consulta el switch y `activate-switch` aplica exclusivamente el plan revisado. Para el primer pin de SSH se proporciona la clave pública verificada en consola mediante `G5_OVS2_HOST_PUB`. El helper verifica su huella. La promoción ya se ejecutó en este laboratorio.

[Guía para probar una VM como switch en una topología propia](docs/consultas/PRUEBA_OPENSTACK_OVS_MANUAL.md)

## 2026-11-21 — R5, reglas por VM y configuración manual de VM4

- **Plano de control.** MPLink1 y MPLink2 llevan gestión/control. Para tráfico de VMs, Linux conmuta en ovs1 y OpenStack en ovs2, incluso entre dos VMs del mismo compute. Server4 es la cabecera y puerta Linux. El agente de server4 comprueba que su interfaz de NAT pertenece al bridge de datos que llega a ovs1. El inventario privado debe indicar la IP externa y la ruta de datos operativas.
- **Reglas del editor.** Cada VM admite reglas IPv4 de entrada por origen y de salida por destino. Puede permitir todo IPv4, ICMP, TCP o UDP, con un puerto o un rango para TCP/UDP. Una VM nueva bloquea conexiones entrantes y permite salida a cualquier IPv4. Una lista vacía bloquea conexiones nuevas en esa dirección. Los borradores anteriores adquieren estos valores al compilarse para un despliegue nuevo.
- **Aplicación.** Cada NIC de VM con política atraviesa un bridge OpenFlow de dos puertos en el OVS central. El filtro usa una zona conntrack por circuito (32768 + VID de transporte, reservada en ese OVS) y admite respuestas a conexiones permitidas. ARP pasa para la resolución de vecinos. Las excepciones DHCP corresponden a la NIC de Internet. El filtro descarta IPv6 y tramas encapsuladas con otra VLAN. Perder los flujos cierra el circuito. El servicio `g5-restore-rules` y el bootstrap reproducen los filtros desde el diario. Un agente anterior rechaza el alta filtrada.
- **Acceso externo.** En OpenStack se conservan la protección de la NIC externa y los límites de origen del operador en Neutron. En Linux, para una VM con Internet y entrada TCP 22 permitida, el driver reserva un puerto externo y registra el destino SSH en el historial. Los demás servicios Linux accesibles desde fuera requieren su publicación DNAT. La política sigue aplicándose al tráfico privado.
- **Demostración EX2, pasos 15–17.** Importe `templates/ex2-vm4-ovs.topology.json`. Sustituya `192.0.2.10/32` en VM4 y VM5 por el origen real que verán al recibir SSH. Desde **Consola** en VM4 identifique la NIC de la ruta por defecto con `ip -4 route`. Con OVS instalado, cree el bridge y añada solo los tres puertos de datos sin IP. Asigne 10.100.10.1/24, .3/24 y .5/24 en los extremos de VM1, VM3 y VM5, respectivamente. La plantilla permite ICMP de esa subred en VM4 y VM5. Compruebe ARP en VM3 y VM5, los tres ecos unicast de VM1 a VM5, ping externo desde VM4/VM5 y SSH desde el origen autorizado. Para demostrar bloqueo, pruebe un puerto con un servicio escuchando desde un origen excluido.
- **Activación.** Desde un checkout actualizado con el inventario privado de fase 2 y acceso administrativo a los nodos, instale los agentes con `python3 -m g5.manage --config RUTA_CLUSTER install-agents --nodes ovs1,ovs2,server4 --skip-packages`. Revise el plan de circuitos en ambos switches y el enlace externo de cada proveedor. En el servidor app, desde la raíz del checkout actualizado, reconstruya los servicios con `docker compose -f deploy/compose.yaml up -d --build --no-deps topology-manager platform-manager web`. El túnel al puerto 18080 permite comprobar el editor. La validación física requiere capturas en el switch correspondiente y en un host que no participe en el enlace.
- **Evidencia.** Hay pruebas de compilación, reserva de VLAN, política IPv4, DHCP, publicación SSH y exportación. El workflow de Linux prueba con OVS del kernel el filtrado entre VMs de un compute, las respuestas, la restauración de flujos, la reutilización de VLAN y un switch invitado de tres puertos simulado con un bridge OVS independiente. En ese caso comprueba con tcpdump que el tercer extremo ve ARP y que los ecos unicast llegan a su destino. La aceptación de EX2 queda pendiente de la ejecución en los dos clústeres G5.

## 2026-11-21 — Red central por clúster y VM switch (implementación local)

- El editor vincula cada borrador con Linux u OpenStack y ofrece servidores del clúster al seleccionar una VM. El usuario escribe el nombre del slice. En altas nuevas de OpenStack ese nombre identifica al proyecto Keystone. El diario conserva el UUID, los IDs de recursos y una marca de propiedad para recuperación.
- El platform-manager de fase 2 exige un inventario privado de circuitos antes de admitir nuevos slices. Cada NIC reserva su VLAN de transporte, incluso entre VMs del mismo servidor. El agente de ovs1 (Linux) u ovs2 (OpenStack) une los extremos por segmento y los devuelve a cuarentena al borrar. Los planes existentes conservan su transporte.
- En Linux el gateway reserva DHCP para la NIC primaria de las VMs autorizadas. En OpenStack los circuitos internos se crean sin DHCP. Solo la VM con Internet recibe acceso al segmento externo. Una IP fija en Neutron es una reserva de IPAM. La prueba de DHCP del laboratorio requiere observar las ofertas en los invitados.
- La primera versión ofrecía configuración automática de OVS para VM4. Los borradores que ya la seleccionaron conservan esa opción. La plantilla vigente usa la configuración manual descrita arriba.
- El mapa VNRT del equipo está en `config/fase2-links.json`. Enlaces 2–5: server1–4 a ovs1; enlaces 7–9: worker1–3 a ovs2; enlace 6: headnode a ovs2. La celda MPLink2 del enlace 17 no contiene una MAC válida. El agente resuelve los nombres de NIC por la MAC física y rechaza identidades ambiguas. El inventario de Neutron en `docs/evidencias/F0/inventario_openstack_20261103.json` documenta VLAN de tenant sobre physnet1/br-vlan y red external flat sobre physnet0/br-provider en el headnode.
- `scripts/plan_fase2_fabric.py --help` genera fragmentos de configuración con las MAC del mapa y rangos VLAN asignados por el operador. `g5.manage circuit_plan` muestra en cada OVS qué puertos y VLAN cambiaría el bootstrap. El bootstrap central prepara patches y limita los VID de los circuitos al uplink correspondiente en los bridges existentes. Para Internet de OpenStack se admite un circuito permanente por el enlace 6 al headnode. Debe conectarse allí al dominio flat de external. Los enlaces de gateway 25/26 no se presuponen accesos directos al DHCP.
- Verificación final local: 154 pruebas del núcleo, 70 de microservicios y 4 del visor web aprobadas; contratos OpenAPI al día, compilación de producción y recorrido en Chrome con datos de prueba. Pendientes de laboratorio: asignación exclusiva de VID, acceso de servicio a ambos OVS, revisión del plan OVSDB, conexión flat en el headnode y pruebas con capturas para ambos proveedores. Las conexiones SSH de solo lectura a app y headnode agotaron el tiempo de espera desde este entorno. Activar el nuevo platform-manager antes de preparar los circuitos impide altas nuevas.

## 2026-11-20 — Pruebas de microservicios en GitHub Actions

El workflow `tests` omitía `vm-placement` y `monitoring`. Ahora instala las dependencias fijadas de los siete servicios y construye con esa misma lista la ruta de importación para las pruebas y la exportación de contratos OpenAPI.

## 2026-11-20 — Visualizador de topología en slices (web, pendiente de despliegue)

- **Nuevo slice** muestra el lienzo de React Flow bajo la vista previa compilada. Las topologías predefinidas, las guardadas y las que se reciben desde el editor conservan las posiciones y los segmentos del documento.
- **Detalle de slice** muestra el lienzo bajo la tabla de VMs, en el lugar del resumen de placement y la ayuda de consola. El detalle de la API proporciona VMs y redes por VM. La web distribuye los nodos y deduce las conexiones de esas membresías. Dos miembros se representan con un enlace directo. Las redes de otro tamaño y las conexiones adicionales entre el mismo par tienen un nodo de red.
- Ambos visores permiten navegar, ampliar y encuadrar. La edición sigue en Topologías. El cambio de ejecución se limita al servicio Compose `web`.
- Verificación local con `npm run build` en `services/web`, cuatro pruebas con `node --test services/web/tests/topology-viewer.test.js` desde la raíz y navegación en Chrome con datos de prueba.

## Punto de reanudación (2026-11-15, cierre de sesión tarde) — LEER PRIMERO
- **Rama `fase2` en GitHub = 5f8c098** (push hecho, `bash scripts/verificar.sh` en verde). App server `~/g5-app`:
  platform-manager en **1345564**, monitoring y web en **039761c**, slice/topology-manager en db92390.
- **Nube limpia:** slices de prueba borrados. Flavors G5: `g5-1c-512m-1g`, `g5-1c-1g-4g`, `g5-1c-512m-4g`
  (0,5 GB, como el Anexo). Glance: `cirros`, `cirros-062`, `ubuntu-24.04-minimal-cloudimg-amd64`.
- **Hecho hoy (MS-20, MS-21):** modo de proveedor automático probado en el clúster (Linux rechaza la red RFC1918 →
  OpenStack); paso 4 `stress-ng` en OpenStack con **uso real medido** en Recursos (diagnósticos de Nova + carga de
  cada compute; vm1 a 1,00 CPU bajo carga); MTU 1400 automático en la NIC de Internet (cloud-init `bootcmd`);
  enlaces «sin IP» en OpenStack con subredes de relleno 10.255.x.0/28 que se quitan del netplan; pasos **15b–d ✅**
  en OpenStack. **15e ❌**: el unicast se pierde entre worker2 y worker1 (probable aprendizaje de MAC compartido
  entre VLANs en el tramo físico); mitigación en un solo compute imposible (9 GB de disco = 2 Ubuntu por compute).
- **Acceso de diagnóstico a VMs:** clave `~/.ssh/g5_vm_ed25519` en `g5-gw` (la privada no sale de ahí; la pública
  en el app server `/home/ubuntu/.ssh/g5_vm_ed25519.pub`), helper `~/g5vm.sh` en g5-gw; desde fuera:
  `ssh -J g5-gw alumno@<ip external>`. Smoke con `--ssh-key ARCHIVO.pub` y `--keep`.
- **Bloqueado por el JP** (mensaje por redactar): (1) tramo físico entre computes que aprenda MACs por VLAN (15e);
  (2) más disco en computes OpenStack (9 GB) o arranque desde volumen; (3) ruta VPN a 10.60.10.0/24 (SSH directo,
  paso 17); (4) disco de los servidores Linux (Ubuntu 4 GB ≈ 8 GB reservables, hay ≈ 6,5 GB); (5) 2,5 GB del Anexo
  vs 3,5 GiB de la imagen; (6) zona/rol de server4; (7) SSH a los workers (paso 6); (8) aceptar la subred de relleno.
- **Siguiente (sin depender del JP):** redactar el mensaje al JP con MS-20/MS-21; docs: HLD (BCDP v2 en vez de BFD;
  R5 «self-service» vs rúbrica → contradicción), REPORTE_CUMPLIMIENTO_EX2, informe del plan de pruebas (MS-17..21),
  rutas de guías en CLAUDE.md (`Laboratorio_md/LAB5/`, `LAB6/`); reinstalar agentes Linux (sudo del usuario);
  importar Ubuntu 20.04 (`Proyecto/Images/focal-server-cloudimg-amd64.img`); decidir los archivos locales sin
  commitear del usuario (`Contexto_md/`, `Laboratorio_md/LAB5-7`, notebooks, etc.); R5-I-06 sin empezar.
- **Prueba de humo:** `python3 scripts/smoke_gateway_slices.py --user admin123 --template templates/ubuntu-2vm.json
  --provider openstack --guest-user alumno [--internet vm1] [--ssh-key K.pub] [--keep] --hold 600` (el usuario
  escribe las contraseñas en una pestaña nueva; contraseña de VM 8..72 caracteres).

## Estado general
- **F0 (auditoría) y F1 (núcleo de Slice Manager agnóstico + driver OpenStack) terminadas.**
  Crear, consultar y borrar un slice en OpenStack desde la API G5 funciona y está probado en el clúster real.
- Código en `github.com/DavidEscobal/Ingenier-aDeRedesCloud-G5`, rama **`fase2`** (integra la rama `app`: gateway, IAM, slice-manager; `main` = EX1 sin tocar).
  El repositorio es **público**; el enunciado pide privado (lo decide el dueño, David Escobal).
- Suite automática: **89 pruebas OK** del núcleo (`PYTHONPATH=tools/winshim python -m unittest discover -s tests`)
  y **14 OK** de los servicios `app` (`tests/app`, requiere las dependencias de `services/*/requirements.lock`).
- **Arquitectura: microservicios en Docker Compose (D-08) + interfaz web (D-10).** Slice Manager NO está completo:
  falta conectarlo al platform-manager, Topology Manager, borradores, edición, VM Placement
  y red/seguridad en OpenStack (ver "Próxima sesión").

## Implementación actual (rama `fase2`)
| Componente | Archivo | Estado |
|---|---|---|
| API REST (multiproveedor), auth por token, OpenAPI 2.1.0 | `g5/api.py`, `api/openapi.json` | Implementado |
| Validación genérica + por proveedor | `g5/model.py`, `g5/drivers/*` | Implementado |
| Contrato `ProviderDriver` + `OpContext` | `g5/drivers/base.py`, `g5/domain.py` | Implementado |
| Driver Linux (EX1: QEMU/OVS/QinQ/NAT) | `g5/drivers/linux.py`, `g5/agent.py` | Implementado (config de fase 1; falta `cluster.json` de fase 2) |
| Driver OpenStack (proyecto por slice, VLAN, puertos, VMs, consola) | `g5/drivers/openstack/` | Implementado y probado en real |
| Store: reservas, idempotencia, `provider`, diario `resources` | `g5/store.py` | Implementado |
| Engine: cola local, reintentos, compensación, estados | `g5/engine.py` | Implementado |
| CLI / demo / web mínima (EX1) | `g5/cli.py`, `g5/demo.py`, `g5/web.py` | Existente (web solo plantillas Linux) |
| Plantillas | `templates/ex1.json`, `lineal.json`, `anillo.json` (Linux, fijas), `templates/os-lineal.json` | Fijas; sin generadores |

Historial de la auditoría F0 del código EX1: commit `b04a466`; limitaciones originales: worker obligatorio,
plantillas escritas a mano, secuencia Linux fija (resuelto con `LinuxDriver`), web con token admin, sin Topology
Manager / Placement / IAM con login.

## Estado de la infraestructura (para no romper nada)
- **App server** (`ssh g5-app`, 10.20.11.248): EX1/F1 en `~/g5-orchestrator` (commit f23b9cb),
  credenciales locales de la API en `config/` (600), base de la prueba en `state-f1/`. **API temporal detenida (2026-11-08).**
  Credenciales OpenStack en `~/.g5/openstack.env` (600, no leer ni imprimir).
- **Docker 28.1.1 + Compose v2.35.1** instalados (2026-11-08); `ubuntu` en el grupo `docker`; linger activado.
  Código de microservicios en `~/g5-app` (copia de `fase2`, revisión en `~/g5-app/REVISION`); imágenes
  `g5-app-{gateway,iam,slice-manager,platform-manager}` construidas. Ningún contenedor levantado aún.
- **Microservicios corriendo (2026-11-10):** `iam`, `slice-manager`, `gateway` en Docker, los tres *healthy*; solo el
  gateway publica `127.0.0.1:8000`. IAM inicializado (admin `admin123`; contraseña solo la conoce el usuario).
  Salud, 401 sin credenciales, login, rol admin y revocación verificados: `docs/evidencias/F2/MS-01_*.md` (7/7 OK).
  El volumen `g5-app_iam-data` lo creó una revisión manual (aviso inofensivo de Compose); contiene `iam.db` y `jwt.key`.
- **Platform-manager + os-tunnel corriendo (2026-11-10):** perfil `platform`; `os-tunnel` (sidecar elegido por el
  usuario) reenvía 5000/8774/9696/9292/6080 vía gateway dentro de la red `control`; `g5-tunnels` del host intacto.
  Config en `~/g5-app/deploy/platform-config/` (700/600). API autenticada y Keystone/Nova/Neutron/Glance
  verificados desde el contenedor, solo lectura: `docs/evidencias/F2/MS-02_*.md`.
- **Despliegue desde el contenedor (2026-11-10):** MS-03 falló por falta de disco (flavor de 4 GB; compensación
  correcta). Con autorización se creó el flavor público **`g5-1c-512m-1g`** (1 GB raíz) y `templates/os-lineal-1g.json`:
  **MS-04 READY en 20 s** (3 VMs ACTIVE, VLAN 215/574, IP fijas) y borrado limpio en 20 s.
  Capacidad de los computes: 9 GB de disco c/u; las VMs de `lab5` y `topo1_lab6` ocupan casi todo worker1 y worker2.
- **Paso 5 hecho (MS-05, 2026-11-10):** login → crear `os-lineal-1g` **por el gateway** → READY en 20 s → listado con
  dueño/curso → borrado DELETED en 15 s, 8/8 OK; OpenStack limpio. Curso `TEL141` creado en IAM. Identidad de servicio
  `slice-manager` en `platform-config/keys.json` (token 644 en carpeta 700).
- **Roles en real (MS-06, 2026-11-10):** prof1 crea y borra un slice real; prof2 y alumno1 aislados (404), alumno y
  curso ajeno rechazados (403), admin ve todo: 13/13. IAM tiene `prof1`, `prof2`, `alumno1` en TEL141 (contraseñas
  aleatorias desconocidas; el admin las restablece si se necesitan para la demo).
- **Web parte 1 desplegada (2026-11-10):** servicio `web` (React + Vite, nginx sin privilegios) en `127.0.0.1:8080`
  del app server; `/api` → gateway. Login, menú por rol, Mis slices (estado en vivo, borrar), detalle con eventos y
  Nuevo slice (plantilla os-lineal-1g). Acceso: `ssh -N -L 8080:127.0.0.1:8080 g5-app`. **MS-07:** el usuario creó y borró `os-lineal-grupo5`
  desde el navegador (READY y borrado limpio).
- **Paso 6 implementado (2026-11-10):** servicio `topology-manager` (FastAPI + SQLite, volumen `topology-data`):
  generadores lineal/anillo/malla/árbol/bus/estrella, combinación, borradores versionados, import/export y
  compilación a spec (10.60.k.0/24). Web parte 2: Topologías + editor React Flow + desplegar como slice. 8 servicios
  healthy en el app server. **MS-08:** el usuario combinó anillo + árbol, guardó v1/v2, exportó/importó, desplegó
  6 VMs (READY en worker1-3) y borró; OpenStack limpio.
- **Consola por VM desde la web (MS-09, 2026-11-10):** botón Consola en el detalle; noVNC vía `/console/` de la web.
- **Asignación profesor → alumno (MS-10, 2026-11-10, D-14):** prof1 creó y asignó un slice real; alumno1 lo vio y abrió la
  consola; IAM auditó cada acceso. `prof1`/`alumno1` tienen contraseñas que conoce el usuario (demo).
- **Importar imágenes (MS-11, 2026-11-10, D-15):** el admin importó `cirros-062` desde la web a Glance (20 MB, SHA-256
  registrado) y desplegó 2 VMs con ella (ACTIVE). 9 servicios healthy.
- **Punto de reanudación (2026-11-10, cierre de sesión):** R1B casi completo (pausados: editar slices desplegados por
  decisión del usuario; consumo de recursos espera D-13). R3 completo. R4 y R5 sin implementar; el grupo aún no define
  la heurística (D-07). En el clúster sigue activo el slice `lineal-2` (2 VMs `cirros-062` en worker3): borrarlo.
- **Plan acordado para la próxima sesión (sin depender de la heurística):**
  1. Probar que Nova acepta un host forzado (`availability_zone` `nova:<worker>`) con 1 VM temporal — **pedir
     autorización** (crea recursos).
  2. Inventario de recursos de ambas plataformas (OpenStack `os-hypervisors`; Linux vía agente) + marco de placement con
     contrato (slice completo → asignación o rechazo con motivo, límite de tiempo) y algoritmo **provisional** (WFD)
     intercambiable. Base también de D-13 y del consumo en la web.
  3. R5 en OpenStack: reglas de seguridad por slice, salida a Internet y SSH desde fuera (revisar qué permite el lab).
  4. R0: actualizar HLD y reporte de pruebas con MS-01..MS-11.
  Opcional: propuesta escrita de heurística para que el grupo decida D-07. Linux de fase 2 requiere que el grupo
  elija el nodo gateway de slices y autorizar SSH gateway→nodos e instalar el agente. **Pendiente por decisión del usuario (2026-11-10):** edición de slices ya
  desplegados (requiere aplicar diferencias en OpenStack con compensación). Consumo de recursos: espera D-13.
- `fase2` local va **varios commits por delante** de `origin/fase2`, sin push (pendiente de autorización).
- Túneles: servicio de usuario `g5-tunnels` activo (`systemctl --user status g5-tunnels`).
- **Gateway** (`ssh g5-gw`): llave del app server autorizada solo para túneles; respaldo en
  `~/.ssh/authorized_keys.bak-20261103`. No se tocó iptables.
- **OpenStack** (2026-11-08): ningún recurso `g5-*`. Existen proyectos de laboratorio `lab5` (2 VMs) y `topo1_lab6`
  (3 VMs, 3 redes) que no son del orquestador. **Borrados el 2026-11-15 por pedido del usuario** (sin uso desde el
  24/10 y el 5/11: CPU ≈ 0,6 %, solo el tráfico del arranque): 5 VMs, 10 puertos (2 en `external`; la red `external`
  de admin intacta), 4 subredes, 4 redes, 2 grupos `default` y los 2 proyectos. Sin routers, IPs flotantes ni
  volúmenes. Libera 5 vCPU, 2,5 GB RAM y 20 GB de disco comprometido. Quedan solo `admin`, `cloud_admin`, `service`.
- Acceso desde la PC del usuario: alias `g5-app` y `g5-gw` en `~/.ssh/config` con la llave `id_ed25519_g5`.

## Inventario de fase 2 verificado (2026-11-03, solo lectura)
- app server: `app`, 10.20.11.248/24 (DHCP), Ubuntu 20.04.2, Python 3.8.10; sin interfaz en MGMT 1/2.
- gateway: 10.20.11.245 (ens3), 192.168.201.10 (ens4, MGMT 1), 192.168.202.10 (ens5, MGMT 2); `ip_forward=1`;
  `iptables-persistent` instalado; FORWARD policy ACCEPT; MASQUERADE de salida por ens3.
- Gestión (de `/etc/iptables/rules.v4`, mayo 2025): server1–4 = 192.168.201.1–4, ovs1 = .201.5;
  headnode = 192.168.202.1, worker1–3 = .202.2–4, ovs2 = .202.5.
- Desde el gateway responden Keystone (300), Nova (200), Neutron (200), Glance (300), noVNC (404 en raíz), Horizon (200).
- Desde el app server no responde ninguna API (sin ruta a 192.168.202.0/24, sin DNAT de APIs).
- Control Network (diagrama de fase 2, líneas rojas app↔OVS_1/OVS_2): el app server tiene `ens4` y `ens5`
  UP **sin IP**; el gateway tiene `ens6` y `ens7` DOWN (probables troncales hacia OVS_1/OVS_2). Sin configurar.
  Relevante para R5-I-06 (control dinámico del switch) y R5-I-04 (salida a Internet); se planifica en F4.
- Túneles D-06 activos en el app server (llave `~/.ssh/id_ed25519_g5_gw`, autorizada en el gateway con
  `restrict`, `from="10.20.11.248"` y `permitopen` a los 6 puertos). Keystone respondió 201 con token
  acotado a `cloud_admin`/`Cloud` (roles admin, member, reader). El catálogo anuncia `http://controller:<puerto>`
  y también Placement en :8778, que aún no tiene túnel.
- Los túneles corren como servicio systemd de usuario `g5-tunnels` (`~/.config/systemd/user/g5-tunnels.service`,
  `Restart=always`, 10 s, máx. 20 reinicios en 10 min). Probado: tras matar el proceso se relanzó solo (NRestarts=1).
  **Pendiente:** `sudo loginctl enable-linger ubuntu` (Linger=no) para que arranque tras reiniciar el app server sin sesión abierta.

## Inventario Linux de fase 2 (2026-11-12, solo lectura, R2)
- server1–4 = 192.168.201.1–4 (`ens3` gestión; `ens4` UP sin IP = red de datos hacia el switch). Acceso solo con
  contraseña (`ssh -J g5-gw ubuntu@…`); nuestra llave no está autorizada; `sudo` pide contraseña.
- server1–3: 4 vCPU, 3,9 GB RAM, ~6,7 GB de disco libre. server4: 4 vCPU, **7,9 GB RAM**, 6,7 GB libres.
- Los 4: `/dev/kvm`, Open vSwitch 2.13.8, salida a Internet. **QEMU 4.2.1, qemu-utils y genisoimage instalados por el usuario (2026-11-12)**. Alias SSH `g5-s1..4` (llave `id_ed25519_g5` autorizada en los 4).
- Switch (192.168.201.5): no responde desde el gateway ("No route to host").
- **Agente EX1 instalado en server1–4 (2026-11-12)** por el usuario (sudo limitado al agente; `g5qemu` en workers).
  `config/cluster.json` provisional de fase 2 (gitignored; roles como EX1). `manage doctor`: los 4 nodos `ok`.
- **Prueba del switch (2026-11-12):** VLAN 1000 en `ens4` server1↔server2: ping 3/3. El switch de fase 2 ya deja
  pasar tramas etiquetadas sin configurarlo; interfaces de prueba borradas (verificado).
- **Switch administrado opcional** en el driver Linux (commit 57d17e9; test `test_phase2_without_managed_switch_skips_fabric`).
  `cluster.json` de fase 2 sin `switch`. **`manage bootstrap` OK en server1–4 (2026-11-12):** `br-int` con `ens4`,
  QinQ habilitado; `ip_forward=1` solo en server4 (puerta). Siguiente: desplegar `lineal` de prueba desde la PC.
- **MS-12 (2026-11-13): slice Linux de 2 VMs (server1↔server2) con ping 3/3 en ambos sentidos.** Antes falló por
  `dhcpcd` de CirrOS 0.6 (ráfagas MLD, ARP sin respuesta); corregido en el agente (dhcpcd/IPv6 fuera, tope 10 Mbit/s
  por TAP, diagnósticos sin sudo del usuario). Pendiente R2: Internet por server4, SSH publicado, VNC, integración
  con el platform-manager (requiere ampliar `permitopen` del gateway hacia 192.168.201.1-4:22).
- **MS-13 (2026-11-13): Internet selectivo y consola en Linux de fase 2.** vm1 sale a 8.8.8.8 (3/3) por el
  namespace del slice en server4; vm2 sin ruta, como se pidió; VNC de ambas responde `RFB 003.008` por túnel SSH.
  Borrado sin restos (ni namespaces). Pendiente: SSH publicado, topología de más VMs, integración con la web.
- **Integración R2, fase A (2026-11-13, autorizada por el usuario):** llave exclusiva `id_ed25519_linux` en
  `platform-config/ssh/` del app server (no sale de ahí). Gateway: línea nueva `restrict,port-forwarding,
  command="/bin/false",from="10.20.11.248"` con `permitopen` solo a 192.168.201.1-4:22 (respaldo
  `~/.ssh/authorized_keys.bak-20261113`; línea de OpenStack intacta; no ejecuta comandos, verificado).
  server1–4: la llave solo se acepta `from="192.168.201.10"` (respaldos `.bak-20261113`). `platform-config/ssh/config`
  con salto `g5gw`; known_hosts con huellas ECDSA verificadas contra cada servidor (server3=server4 y
  server1=gateway comparten llave de host: imágenes clonadas). `cluster.json` del app server con la sección Linux de
  fase 2 (respaldo `.bak-20261113`), OpenStack intacto. Código del app server actualizado a 55d7f20; solo se
  reconstruyó `platform-manager`. `doctor` desde el contenedor: server1–4 ok. Siguiente: fase B (imagen CirrOS en el
  almacén Linux) y fase C (compilador/web/consola Linux).
- **MS-14 (2026-11-13): slice Linux creado y borrado DESDE LA WEB** (editor → proveedor Linux). Adaptador neutral→Linux
  en el platform-manager (C-VLAN, reparto rotativo provisional server1–3, CirrOS), imagen traída de Glance y
  verificada con `qemu-img` (a8772ca). Ping 3/3 en ambos sentidos; borrado sin restos. READY tardó 391 s por los
  reintentos de `guest_setup`. **Pendientes R2:** acelerar `guest_setup` (esperar fin de arranque), consola Linux
  en el navegador, Internet/publicaciones desde el editor, placement real (D-07).
- **Arranque de CirrOS acelerado (2026-11-13): de 391 s a 57 s hasta READY, sin reintentos.** Diagnóstico con el
  registro de consola nuevo (`console.log` + `diag_console`): (1) el agente tomaba una línea del arranque por prompt y
  escribía el payload a los 3 s → ahora confirma el shell con `echo G5RDY$((6*7))`; (2) CirrOS 0.6 exige meta-data
  NoCloud en JSON (`json2fstree`) → corregido, `datasource: nocloud local`, 0 reintentos EC2 (antes 20, ~55 s);
  (3) virtio-rng para entropía. Ping 3/3 en ambos sentidos, vigilante 1 trama/10 s. Agente 0214bacb en server1–3;
  server4 reinstalado después (0214bacb en los 4). Orquestador: llamada a guest_setup > espera del agente (cdef4d7).
- **MS-15 (2026-11-13): consola noVNC de VMs Linux desde la web.** `/lconsole/` (nginx) → websockify+noVNC en el
  platform-manager (:6080, red interna, token que vence; túnel de 10 min) → túnel SSH al VNC del worker. Llave del
  orquestador en server1–4 ahora `from="192.168.201.10",no-agent-forwarding,no-X11-forwarding,permitopen="127.0.0.1:*"`
  (cambio hecho por el usuario; respaldo `authorized_keys.bak-consola`); reenviar a otros equipos sigue prohibido
  (verificado).
- **MS-16 (2026-11-13): salida a Internet por VM desde el editor (Linux).** Casilla en el editor; el adaptador da a
  cada VM con Internet una red de acceso propia (`10.200.i.0/27`, NIC `inet0`) hacia la puerta del slice (24abd2b).
  n1 → 8.8.8.8 3/3; n2 sin ruta; enlace n1↔n2 3/3. Pendiente R2: SSH publicado (ruta 10.60.9.0/24 en el gateway,
  coordinar con el JP), topología grande y concurrencia, placement (D-07).
- Gateway: `ens6` DOWN; **`ens7` ahora UP con 172.31.255.1/30** y existe la ruta `10.60.10.0/24 via 192.168.202.1`
  (cambios ajenos a esta sesión, posteriores al 2026-11-03: averiguar quién los hizo). No hay ruta para `10.60.9.0/24`.
- Para R2 falta: autorizar llave en los servidores, resolver sudo para el agente, instalar QEMU, ubicar el switch,
  decidir el nodo puerta de los slices Linux y escribir `cluster.json` de fase 2.

## Inventario OpenStack (2026-11-03, solo lectura)
Evidencia: `docs/evidencias/F0/inventario_openstack_20261103.json` (sin tokens).
- Servicios: Keystone, Nova (conductor/scheduler en headnode; compute en worker1–3, todos `up`),
  Neutron (agentes OVS en headnode y workers, DHCP, L3, metadata vivos), Glance, Placement en catálogo.
- Nova API v2.1, microversión 2.1–**2.87** (permite fijar host ≥2.74).
- Zonas: `nova` = worker1–3; `internal` = headnode. No hay más zonas definidas.
- Hypervisors (4 vCPU, 3935 MB, **9 GB disco** cada uno): worker1 y worker3 con 1 VM (4 GB disco usados),
  worker2 vacío. El disco es el recurso más escaso.
- Redes: `link_1` (lab5) **vlan / physnet1 / VLAN 319**, port security desactivado; `external` flat/physnet0
  172.20.15.0/24 compartida. No hay redes VXLAN ni routers.
  **Actualización 2026-11-15 (solo lectura):** `external` sigue flat/physnet0, compartida y `router:external`, pero su
  subred ahora es **10.60.10.0/24** (el rango OpenStack de G5), gateway 10.60.10.1, DHCP .10–.250, DNS 8.8.8.8;
  sin routers ni floating IPs. Base de R5 en OpenStack (e022c9c).
- Proyectos del dominio `Cloud`: `cloud_admin`, `lab5` (instance_1 en worker1, instance_2 en worker3; no tocar).
- Flavor `512MBRAM_1VCPUs_4GBRoot`; imagen `cirros` (qcow2, pública).
- Cuotas `cloud_admin`: 10 instancias, 20 cores, 50 GB RAM; Neutron 100 redes / 500 puertos.

## Fase 1 — implementación y primera prueba real (2026-11-03)
Commits en `fase2`: refactor `LinuxDriver` (08534ef), Store multiproveedor (8ddde75), cliente REST
OpenStack (6d30f56), driver OpenStack (9fd8024), API multiproveedor (f23b9cb). 83 pruebas automáticas OK
(Windows con stubs, OpenStack falso). Publicado en `origin/fase2`.

Prueba real en el clúster (código f23b9cb desplegado en `~/g5-orchestrator` del app server, API temporal en
127.0.0.1:8085, base `state-f1`):
- **TC-1.5.3 PASS** — `templates/os-lineal.json` creado por la API G5 en 20,3 s: proyecto `g5-be4b301b…`,
  redes vlan/physnet1 (VLAN 103 y 345, sin túneles), 4 puertos con IPs fijas, vm1/vm3 en worker2 y vm2 en
  worker1 (enlaces entre hosts), todas ACTIVE. Evidencia: `docs/evidencias/F1/TC-1.5.3_*.json`.
  Horizon: `docs/evidencias/F1/TC-1.5.4_horizon_resumen_uso.png` (faltan capturas de Instances/Topology y ping).
- **TC-1.7.2 PASS** — borrado por la API G5 en 18,1 s: sin proyecto, servidores, redes, subredes ni puertos
  `g5-*`; diario con 12 recursos DELETED; OpenStack quedó igual que antes (solo lab5 y la red external).
  Evidencia: `docs/evidencias/F1/TC-1.7.2_*.json`. API temporal detenida.
- Riesgo observado: con 3 VMs de 4 GB el disco de worker1/worker2 llega a 8/9 GB. Coordinar pruebas.

## LAB6 2026-2 (guía `GUIA_LAB6_TEL141_2026-2`)
- **Informe previo: jueves 5 de noviembre de 2026.** Evaluación continua (explicación del plan): domingo 8 de noviembre, 23:59.
  Las fechas del enunciado del proyecto son de 2025-2 y no se usan para el calendario.
- Actividad 2: `docs/pruebas/PLAN_PRUEBAS_SLICE_MANAGER.md` y `.docx` — 51 casos (12 PASS [REAL], 22 PASS [AUT],
  17 NT por funciones pendientes de F2–F4). El plan está redactado; Slice Manager **no** está completo.
- Actividad 1: la ejecuta el grupo en el headnode con `docs/pruebas/LAB6_ACTIVIDAD1_GUIA_EJECUCION.md`.

## R4 VM Placement y monitoreo D-13 (2026-11-14, implementado; **desplegado y probado de punta a punta 2026-11-15**)
Diseño acordado con el grupo y el JP (`vm-placement_md/`): BCDP v2. Respeta la arquitectura: el **Slice Manager**
coordina Monitoreo → VM Placement → platform-manager (que reserva de forma atómica).
- `services/vm-placement` (fc5835e): BCDP v2 de `bcdp2.py` con la misma lógica, validador, VMs fijadas, zona, salud,
  telemetría vencida (> 15 s), límite de 1 s y motivo de rechazo. Pruebas: control del HLD Z=2, regresión de la guía
  (Z medio 6,2/15,2/19,1), validador, timeout, determinismo.
- Agente `metrics` + `GET /v1/metrics` del platform-manager (6c705df): CPU real por host y VM, RAM, disco; OpenStack por
  la API de Nova (hipervisores + zona de los agregados). Sin CPU real en OpenStack (sin acceso a los workers).
- `services/monitoring` (76a134d): muestra cada 10 s, 24 h en SQLite, `/v1/monitoring/state` y `/history`; gateway y
  página Recursos (32cd0d6). Tecnología: microservicio propio; Prometheus/Grafana quedan como extensión de diseño.
- Slice Manager (86d7c2c): plan antes de enviar, candado por proveedor, registro de planes de los últimos 90 s,
  reintento si la reserva falló por capacidad, 409 con motivo; zona elegida en la web.
- **Despliegue (2026-11-15, autorizado por el usuario):** agente `metrics` reinstalado por el usuario en server1–4
  (`/opt/g5-cluster/agent.py`, huella 18ff5f0d, CRLF de la copia Windows; mismo contenido que el commit). App server
  en 837020c; tokens `placement`, `monitoring-read`, `monitoring` (644) y `monitoring` con rol `service` en `keys.json`
  (respaldo `keys.json.bak-20261115`). Construidos y levantados platform-manager, slice-manager, gateway, web,
  vm-placement, monitoring: los 10 contenedores *healthy*.
- **Verificado en real (solo lectura, sin crear recursos):** monitoreo con server1–3 sanos (CPU real 1–2 centésimas) y
  worker1–3 de Nova (zona `nova`, sin agregados); gateway 200 con token y 401 sin él; historial de server1. Planner real
  del slice-manager sin enviar: Linux 3 VMs → server1 (consolida); Linux 12 VMs → 409 «CPU real insuficiente»;
  OpenStack 3 VMs → worker3, worker3, worker1; 10 VMs → 409 por CPU y disco. El app server **no** llega a 9100/22 de
  los servidores (solo por el gateway): confirma el monitoreo por el agente SSH.
- **Hallazgo:** Nova da `disk_available_least` negativo en worker1/worker2; el monitoreo ahora usa `local_gb_used`
  (lo que Nova hace cumplir) y el otro dato solo se informa (837020c). OpenStack queda justo de disco (9 GB/worker; hoy
  5 VMs ajenas ocupan 20 GB).
- **MS-17 (2026-11-15): placement de punta a punta** (`docs/evidencias/F2/MS-17_vm_placement_de_punta_a_punta.md`).
  OpenStack: plan → worker1 para las 3 VMs, confirmado en Nova, READY 25 s, borrado limpio. Linux: plan → server3,
  reserva y QEMU solo en server3; READY en 10 min 16 s porque CirrOS 0.4 espera ~181 s de entropía por VM y un mismo
  servidor crea sus VMs en serie (no es del placement). Todo borrado y verificado en ambos proveedores.
- **Linux acelerado (2026-11-15, 509a6dd desplegado):** cada worker enciende todas sus VMs antes de configurarlas.
  3 VMs en un servidor: `cirros` (0.4) 616 s → 222 s; **`cirros-062` 45,5 s**. Recomendación: usar `cirros-062` en Linux.
  Detalle en MS-17. Pendiente menor: borrado del agente tolerante a interfaz ya inexistente en server4 (hubo un RETRY).
- **Pendiente:** decidir candidatos Linux (hoy server1–3, server4 puerta) y zonas
  (Linux usa `zone` de `cluster.json`, por defecto `linux`; OpenStack, agregados de Nova); actualizar el HLD
  (dice BFD; lo acordado es BCDP v2); paquetes `g5-install` con LF para que la huella coincida con el commit.

## Brecha frente a la demo del Ex2 (referencia: `Contexto_md/Ex2_Validacion_de_Implementacion.md`, 2026-11-13)
El documento es el **Ex2 de 2026-1** (13/07/2026): sirve como referencia de lo que se pedirá; el de 2026-2 puede variar.
Estado por paso: ✅ hecho · 🟡 parcial · ❌ falta.

| Paso | Pide | Estado | Nota |
|---|---|---|---|
| 2 | Zona de disponibilidad con servidores 2–4 (sin server1) | ❌ | Sin concepto de zona; hoy server4 es puerta y server1–3 workers (al revés de lo pedido) |
| 3 | VMs en servidores indicados, Ubuntu 24.04 minimal, 1 GB/1 vCPU | 🟡 | **Servidor por VM en el editor (ce6aafd); host forzado de Nova probado: vm1@worker1 (2026-11-13)**. Falta Ubuntu |
| 4 | Carga con `stress-ng` (80 % RAM/CPU) | 🟡 | **OpenStack: `stress-ng` 80 % CPU/RAM en vm1 Ubuntu, «successful run completed» (MS-20, 2026-11-15)**. **Uso medido en OpenStack (MS-20 §3, 1345564):** CPU y RAM de cada VM de G5 por diagnósticos de Nova + carga del compute; con `stress-ng` vm1 = 1,00 CPU y baja a 0 al terminar. Linux bloqueado por disco |
| 5 | Módulo de monitoreo (asignado y usado) de ambos clústeres | ✅ | Microservicio `monitoring` + página Recursos, desplegado y verificado (2026-11-15) |
| 6 | Procesos QEMU en workers OpenStack | 🟡 | Manual; confirmar acceso SSH a los workers |
| 7 | Explicar placement, no fijo | ✅ | BCDP v2 (`vm-placement`) desde el slice-manager; probado en Linux y OpenStack (MS-17) |
| 8 | Crear `Ex2_GXX_test` en el editor sin desplegar | ✅ | Nombres con mayúsculas y `_` (ce6aafd) |
| 9 | Exportar la topología y explicar parámetros | ✅ | Exportar JSON |
| 10 | Importar como `Ex2_GXX_test_2` | ✅ | Importar + nombres del examen (ce6aafd) |
| 11 | Desplegar en OpenStack según placement | ✅ | Plan → worker1 ×3, confirmado en Nova (MS-17) |
| 12 | Horizon (proyecto y VMs por worker) + QEMU | ✅ | Proyecto `g5-…` por slice |
| 13 | Errores y reintentos | ✅ | Reintentos y compensación |
| 14 | Enlaces punto a punto en Horizon | ✅ | Una red por enlace |
| 15a | VNC a todas las VMs | ✅ | Consola web en Linux y OpenStack |
| 15b | VM4 como OVS con 3 interfaces **sin IP** | 🟡 | Linux probado (2026-11-13). **OpenStack (2026-11-15, MS-21):** subred de relleno 10.255.x.0/28 (Nova exige IP fija) que cloud-init quita del netplan; `br0` con 3 NICs en vm4 funcionando. Arreglo del netplan (9e32610) probado a mano, sin desplegar. Pendiente: aceptación del JP |
| 15c–e | IPs manuales 10.100.10.x, tcpdump, ping | 🟡 | **OpenStack (MS-21):** 15c y 15d ✅ (vm3 solo ve el ARP); 15e ❌ el unicast de vuelta se pierde entre worker2 y worker1 cuando el OVS une VLANs de ambos workers (contraprueba sin vm3: funciona). Probable aprendizaje de MAC compartido entre VLANs en el tramo físico → JP. Mitigación «mismo compute» imposible: 9 GB de disco por compute = 2 VMs Ubuntu |
| 16 | Internet en VM4 y VM5 | 🟡 | Linux ✅ (MS-16); OpenStack **probado (MS-19, 0efd775)**: NIC en la red provider `external` (10.60.10.229 por DHCP, ruta a 10.60.10.1), `apt update` ✅; repetir `ping google.com` (falló la resolución en una prueba) |
| 17 | SSH desde fuera a VM4 y VM5 | 🟡 | OpenStack: el mismo puerto en 10.60.10.0/24 (accesible por la VPN) con grupo de seguridad (solo SSH e ICMP de entrada); **SSH por la VPN: timeout (MS-19): la VPN no publica 10.60.10.0/24** (sí 10.60.9.0/24) → consulta al JP. Linux: depende del rango 10.60.9.0/24 |
| 18 | Borrar y mostrar QEMU | ✅ | — |

**Anexo 1** (6 VMs: anillo VM1–VM2–VM3–VM4 + VM4–VM5–VM6; Internet en VM4 y VM5): la forma se dibuja en el editor ✅;
pide Ubuntu 24.04 minimal y Ubuntu 20.04 con 2,5 GB de disco.

**Pendientes, por prioridad**
1. **Bloqueantes:** ~~monitoreo (D-13); placement R4~~ (hechos, MS-17); imágenes Ubuntu:
   - **Código hecho (2026-11-15, 2f0c721 y ac2c856, tests en verde, sin desplegar):** la web pide usuario, contraseña y
     llaves opcionales al desplegar si alguna VM usa Ubuntu; el slice-manager envía solo el hash SHA-512 crypt; Linux
     acepta Ubuntu (cloud-init NoCloud de EX1); OpenStack manda `user_data` + `config_drive`; tamaño `ubuntu`
     (1 vCPU · 1 GB · 4 GB). Sin llave SSH se habilita SSH con contraseña.
   - **Desplegado (2026-11-15, autorizado):** app server en aae8465 (platform-manager, slice-manager, gateway,
     topology-manager y web reconstruidos; 10 contenedores healthy); flavor público `g5-1c-1g-4g` (1/1024/4) creado en
     Nova; el de 512 MB · 4 GB ya existía (`512MBRAM_1VCPUs_4GBRoot`). Agentes Linux sin reinstalar: con la versión
     anterior una VM Ubuntu sin llave SSH arranca y entra por VNC, pero no acepta SSH con contraseña.
   - **Límite de importación** subido de 1024 a 2048 MB (b71e467, desplegado 2026-11-15: web e image-catalog): la
     web rechazaba la 24.04 del curso (1,5 GB) antes de enviarla. Imágenes locales en `Proyecto/Images/`
     (24.04 minimal 1,5 GB; `focal-server-cloudimg-amd64.img` 942 MB = 20.04). App server con 5 GB libres.
   - **Probado (MS-18, 2026-11-15):** OpenStack ✅ (READY 40 s, cloud-init por config drive, IP fija, login VNC,
     ping, `stress-ng`, `tcpdump`; la imagen trae OVS). Linux ❌ sin recursos creados: (1) la primera descarga de
     Glance (1,5 GB) excede el timeout de 20 s del slice-manager → 504 y slice no registrado; (2) el agente reserva el
     disco completo (4 GiB + base 1,5 GB + margen 2 GiB ≈ 8 GB) y los servidores tienen ≈ 6,5 GB libres. **Decisión
     pendiente:** discos más grandes, aprovisionamiento delgado o margen menor.
   - **Falta:** importar la 24.04 minimal del curso (en `Downloads`, 1,5 GB, disco virtual 3,5 GiB) y la 20.04 (descargarla del Drive del
     curso); probar una VM Ubuntu por proveedor (VNC, red, `stress-ng`, `tcpdump`).
   - **Contradicción para el JP:** el Anexo pide 2,5 GB de disco y la imagen ocupa 3,5 GiB virtuales (Nova y el driver
     Linux rechazan un disco menor) → se usa 4 GB. Con 4 GB, OpenStack (9 GB por worker) admite 6 VMs: el paso 3 (3) y
     el Anexo (6) no caben a la vez. En Linux la reserva admite 6 GB por servidor: 2 VMs de 4 GB en server2 (paso 3)
     no caben sin subir el disco reservable de `cluster.json` (decisión del grupo; qcow2 crece según uso).
2. **Necesarios:** zona de disponibilidad y roles Linux (server2–4 alojan VMs, puerta en otro nodo, según decida el grupo);
   elegir servidor por VM (incluye host forzado en Nova); nombres con mayúsculas y `_`; enlaces sin IP en el editor;
   R5 en OpenStack (Internet y SSH desde fuera) y SSH desde fuera en Linux.
3. **Menores:** acceso a los workers de OpenStack para mostrar QEMU.

**Para llevar al JP:** enlaces sin IP en OpenStack (Nova exige IP fija por puerto: ¿subred sin DHCP en rango reservado es aceptable para el paso 15b?); espacio en los computes de OpenStack; ruta y rango 10.60.9.0/24 (y 10.60.10.0/24) para acceso
externo; qué nodo Linux puede hacer de puerta si server2–4 deben alojar VMs; si la zona de disponibilidad es de Linux,
de OpenStack o de ambos.

## Pendientes que dependen del grupo o de permisos
| Pendiente | Quién | Nota |
|---|---|---|
| Informe previo LAB6 (Actividad 1 en el headnode + pasar el plan al template PAIDEIA) | Grupo | **Jueves 5 nov** |
| Explicación del plan de pruebas (evaluación continua) | Grupo | Domingo 8 nov 23:59 |
| Agregar `permitopen="192.168.202.1:8778"` (Placement) a la llave del gateway | Usuario | Necesario en F3 |
| Aclarar autoría de las reglas `LAB5_DIRECT` (origen 10.8.0.168) en el gateway | Grupo | D-05 en pausa hasta entonces |
| Repositorio privado + coach `fernandoguzmann` como colaborador (triage) | David Escobal | Requisito del enunciado |
| No recrear `cloud_admin`, no tocar proyectos `g5-*`, abrir túneles LAB6 en laptops (no en el app server) | Grupo | Evita romper el orquestador |
| Decidir qué nodo Linux hace de gateway de slices en fase 2 | Grupo | Necesario para el `cluster.json` Linux |
| Carpeta `requerimientos_md/Imagenes/` sin commitear (captura de un portal externo) | Usuario | Decidir si se versiona |

## Próxima sesión: microservicios en el app server y servicio web (D-08, D-10)
Pasos (cada uno con tests y commit propio; autorización antes de cambios remotos):
1. ~~Levantar `iam`, `slice-manager`, `gateway`~~ **Hecho 2026-11-10** (MS-01, 7/7 OK).
2. ~~Platform-manager en compose + acceso a OpenStack~~ **Hecho 2026-11-10** (sidecar `os-tunnel`, MS-02).
3. ~~Paso 5: slice-manager → platform-manager~~ **Hecho 2026-11-10** (D-12, MS-05, 8/8 OK).
4. **Web, parte 1** (D-10): login, menú por rol y "Mis slices" (listar, desplegar Linux/OpenStack, estado, borrar, consola).
5. **Topology-manager + web, parte 2**: generadores lineal, malla, árbol, anillo, bus (esquema versionado); borradores
   (combinar predefinidas, agregar nodos/enlaces, capacidad por VM); exportar/importar; lienzo con React Flow.
   Casos 1.3.2–1.3.5 y 1.2.5.
6. **Edición de slices desplegados** con control de versión (409 si la versión es obsoleta). Casos 1.11.1–1.11.2.
7. **Web, parte 3**: cursos/usuarios (IAM), importar imágenes (image-catalog, solo metadatos), consumo de recursos.
Luego: placement (D-07, cuando se decida la heurística) y monitoreo → `cluster.json` Linux de fase 2 → R5 con
`SwitchController` (D-09).

## Decisiones aprobadas (2026-11-03)
| ID | Decisión | Motivo | Pendiente de verificar |
|---|---|---|---|
| D-01 | El orquestador G5 corre en la VM **app server** de la topología de fase 2 (no en headnode ni en server4). | La topología grupal prevé `app` para la aplicación; headnode queda solo para el control de OpenStack. Reemplaza la propuesta del HLD §3.6 (contradicción C6). | Versión de Python, acceso desde `app` a MGMT 1 (192.168.201.0/24) y MGMT 2 (192.168.202.0/24), resolución de `controller`, puertos expuestos. |
| D-02 | El driver OpenStack usa un **cliente REST propio** (biblioteca estándar `urllib`, igual que el resto de EX1) contra Keystone, Nova, Neutron y Glance; no `openstacksdk`. | Transparencia del uso de tokens y APIs (rúbrica LAB6) y facilidad para simular con mocks. | Microversión de Nova soportada (descubrirla, no fijarla). |
| D-03 | **Un proyecto OpenStack por slice.** | Permite ver cada slice por separado en Horizon (R3, EX2-R3-D-05 / R3-I-06) y simplifica el borrado. | Permisos del usuario de servicio para crear proyectos y asignar roles en el dominio `Cloud`. |
| D-06 | **Vigente:** el app server accede a las APIs OpenStack por **túneles SSH a través del gateway** (puerto 22): `127.0.0.1:55000/58774/59696/59292/56080/50080` → `192.168.202.1:5000/8774/9696/9292/6080/80`. D-05 queda **en pausa**. | En el gateway hay 4 reglas DNAT activas no guardadas (`LAB5_DIRECT`, origen 10.8.0.168) de autoría desconocida; no se toca iptables hasta que el grupo aclare quién las puso y por qué. Los túneles además cifran el tráfico. | Mantener los túneles vivos (reinicio automático); confirmar con el grupo el origen de `LAB5_DIRECT`. |
| D-05 | (En pausa) El app server accede a las APIs OpenStack mediante **DNAT en el gateway** (alternativa LAB6 §4.3), restringido a origen `10.20.11.248`: 55000→5000, 58774→8774, 59696→9696, 59292→9292, 56080→6080, 50080→80 hacia `192.168.202.1`. Aprobado por el grupo y el profesor ("con mucho cuidado"). | El app server no tiene interfaz en MGMT 2; el gateway sí (ens5 192.168.202.10) y ya hace DNAT de SSH. Evita depender de túneles. | Riesgo aceptado: tráfico HTTP sin cifrar en 10.20.11.0/24 (credenciales/tokens). Mitigación: origen restringido, respaldo de reglas antes de cambiar, `netfilter-persistent save` solo tras verificar. Vigilar cambio de IP del app server (DHCP) y recreación del gateway. |
| D-07 | **Pendiente:** heurística de VM Placement **aún no definida**; el módulo no se implementa todavía. | El grupo presentó WFD en una reunión previa; el HLD §4.7 describe BFD y el contexto de Codex (8-nov) propone BFD. Insumo para decidir: `jupyter notebooks-20261106/07_heuristicas_placement.ipynb` (FFD/BFD/WFD vs CP-SAT, misma instancia). | Definir objetivo (balancear vs consolidar), puntuación multidimensional y admisión por slice completo; luego alinear HLD §4.7 (§4.7.1, §4.7.4, §4.7.9, §4.7.10). |
| D-08 | **Microservicios con Docker Compose en el app server.** Implementación inicial: `gateway`, `iam`, `slice-manager` (de la rama `app`), `platform-manager` (núcleo de `fase2`: API, Engine, drivers) y `console`. Después: `topology-manager`, `image-catalog` (solo metadatos), `placement` y `monitoring`. Sin AWS ni NoSQL; cola en base de datos. | El diseño define ~16 módulos lógicos; se implementan los que tienen datos o ciclo de vida propios. Dueños de datos: IAM (usuarios, roles, cursos, asignaciones), slice-manager (borradores y plantillas), platform-manager (slices desplegados, operaciones, reservas, recursos del proveedor). Networking queda dentro de los drivers (como G2). | Verificar CPU/RAM/disco y Docker en el app server; acceso de contenedores a los túneles; credenciales montadas como secretos. |
| D-09 | **Control dinámico de ovs1/ovs2 (R5-I-06) por SSH desde el driver** detrás de una interfaz `SwitchController`; migrar a un servicio `network-controller` por la Control Network solo si el jefe de práctica confirma ese uso. | Funciona con la red de gestión actual (ovs1 192.168.201.5, ovs2 192.168.202.5) y reutiliza el agente de EX1 (candado y registro por slice). | Hoy la S-VLAN es por slice (filtra por slice, no por enlace): evaluar una S-VLAN por enlace. ovs2 lo comparte OpenStack: tocar solo VLANs de slices G5. Inspección de solo lectura y autorización antes de cambiar switches. |
| D-11 | Flavor público **`g5-1c-512m-1g`** (1 vCPU, 512 MB, 1 GB) para slices CirrOS; las plantillas OpenStack usan `disk_gb: 1`. | Con 4 GB por VM y computes de 9 GB solo caben 6 VMs en el clúster (MS-03). CirrOS ocupa 44 MB virtuales. | Si se usan imágenes más grandes (Ubuntu), crear flavors acordes o pedir más disco. |
| D-12 | **Paso 5: slice-manager → platform-manager con token de servicio.** El usuario llama al gateway; el slice-manager obtiene identidad y rol de IAM (`/v1/auth/me`) y autoriza la creación con `slice.create` sobre el curso; llama al platform-manager con su propio token (rol `service` en `keys.json`) y guarda slice → dueño/curso en su SQLite. Consultar/borrar: dueño o admin (404 a terceros). El platform-manager no cambia. | Separa intención (slice-manager) de ejecución (platform-manager) sin exponer el token del usuario al núcleo; reutiliza el control de idempotencia existente (clave derivada por usuario). | IAM aún no tiene identidad de servicio: el slice no se registra como recurso IAM (asignación a alumnos, `professor_can_modify` y cuotas pendientes). |
| D-13 | **Monitoreo: PENDIENTE de decisión.** Opción intermedia propuesta: servicio `monitoring` propio que lee Nova (`os-hypervisors`) y el platform-manager y expone `/metrics`; Prometheus como almacén con historial; `node_exporter` solo en nodos Linux; la web muestra el consumo por rol; Grafana opcional solo para admin. | La rúbrica pide ver el consumo en la UI; el historial sirve al placement (D-07). | Confirmar con el JP si se puede instalar `node_exporter`; retención según el disco del app server (6 GB libres). |
| D-14 | **Asignación de slices a alumnos vía IAM.** Cuando un profesor crea un slice, el slice-manager lo registra en IAM (slice + VMs como recursos) por una ruta interna `PUT /v1/iam/internal/slices/{id}` que solo acepta un token de servicio (no expuesta por el gateway). Asignar/quitar usa las reglas existentes de IAM (`slice.assign`); el alumno asignado ve el slice y abre consolas (`slice.read`, `vm.console`), sin poder borrarlo. Nuevas consultas: alumnos del curso y asignaciones de un recurso. | Reutiliza el modelo académico ya implementado en IAM y separa permisos humanos de la identidad de servicio. | Slices creados por admin no se registran (IAM exige profesor del curso); cuotas aún sin aplicar. |
| D-15 | **Importar imágenes: servicio `image-catalog`** (FastAPI + SQLite, solo metadatos). Solo admin (`image.manage`). La subida viaja en streaming web → gateway → image-catalog → platform-manager → Glance (pública, qcow2/raw, hasta 1 GB), sin tocar el disco del app server; el driver verifica la cabecera qcow2, calcula SHA-256 y borra la imagen si algo falla. Lista para todos: imágenes públicas activas de Glance + metadatos del catálogo; el editor las ofrece. | Cumple "importar imágenes en forma independiente de la plataforma": el catálogo es de G5 y el proveedor materializa. | Linux: la materialización (qcow2 en los nodos) queda para cuando exista su configuración de fase 2; borrar imágenes, pendiente. |
| D-16 | **Direccionamiento interno de los slices: `192.168.k.0/24`** (k = segmento, 1..200; nodo i = `.10+i`), en Linux y OpenStack. `10.60.0.0/16` queda solo para el acceso externo (G5: `10.60.9.0/24` Linux, `10.60.10.0/24` OpenStack). | El documento de cambios reserva `10.60.1–8` para los grupos 1–4: usar `10.60.k` dentro de los slices chocaría con sus rutas al implementar acceso externo (R5, R2-I-09). k ≤ 200 evita las redes de gestión 192.168.201/202. | Confirmar con el grupo; los slices ya creados conservan su direccionamiento. |
| D-10 | **Interfaz web como microservicio `web`** en el mismo compose: React + Vite compilado a estáticos y servido por un contenedor ligero (nginx); lienzo de topologías con React Flow. Solo habla con el gateway. Diseño propio de G5 (G2 es referencia de funcionalidad, no de apariencia). | R1B (12 pts) es la UI: predefinidas, edición, borradores, exportar/importar, capacidad por VM, mis slices, consumo, consola. La demo final debe mostrar el flujo visual ejecutado de verdad sobre el clúster. No toca la lógica probada del núcleo. | Node.js para desarrollo local; el gateway debe exponer las rutas de slices, borradores y consola; TLS en el punto de entrada antes de exponerlo. |
| D-04 | Primera fase de implementación: F0 (auditoría) y luego F1 (núcleo de Slice Manager agnóstico + driver OpenStack mínimo: crear, consultar y eliminar un slice lineal). | Cubre la experiencia del LAB6, R3-I y R1B-I-01, y fija el modelo del que dependen R1B, R4 y R5. | — |

## Restricciones
- No inventar funcionalidades implementadas.
- No declarar pruebas como aprobadas sin evidencia real.
- No modificar infraestructura sin autorización.
- No exponer credenciales ni tokens.
- Mantener trazabilidad entre requerimientos, módulos, pruebas y evidencias.

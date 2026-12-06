# Guía paso a paso para la demostración del Ex2 — Grupo 5

**Para:** presentación previa (sábado 05/12/2026) y presentación final (lunes).
**Base:** el script del Examen 2 (`Contexto_md/Ex2_Validacion_de_Implementacion.md`, pasos 1–18 y Anexo 1), la
rúbrica del Ex2 (`requerimientos_md/Cambios_Fase1_Fase2_Requerimientos_EX2.md`, §5–6) y el enunciado del proyecto.
**Desplegado en g5-app:** rama `os-red-por-enlace`, versión `a442615` (02/12/2026).

> **Cómo leer cada paso.** *Qué pide* (el script) → *Qué hacer* (clics y comandos) → *Qué decir* (lo que suma en
> la rúbrica) → *Qué se debe ver* → *Riesgo / plan B*. Marcas: ✅ probado (con su evidencia MS-xx) · 🟡 probado en
> parte o con un riesgo conocido · ⚠️ verificar hoy en el ensayo. **No presentar como funcionando nada que no haya
> pasado el ensayo.**

---

## 0. Antes de empezar (hoy en el ensayo y 1 h antes)

### 0.1 Checklist

- [ ] **VPN del examen** (`G05_TEL141_Exam.ovpn`) conecta en todas las laptops que se usarán.
- [ ] **Web del orquestador.** Túnel desde la laptop (cmd) y abrir `http://localhost:8080`:
  ```bat
  ssh -L 8080:127.0.0.1:8080 g5-app
  ```
  Login con admin y con un profesor.
- [ ] En g5-app, todos los contenedores `healthy`:
  ```bat
  ssh g5-app "cd ~/g5-app && docker compose -f deploy/compose.yaml ps"
  ```
- [ ] **Grafana** (`http://localhost:8080/grafana/`) abre los dashboards *G5 Capacidad*, *G5 Plataforma* y
  *G5 Seguridad*. La página **Alertas** de la web está en 0.
- [ ] **Horizon** abre con el usuario admin.
- [ ] **SSH a los servidores** para los procesos QEMU (pasos 6, 12 y 18), con los puertos de la tabla de la fase 2:
  server2–4 → `5812–5814`; worker1–3 → `5822–5824` (todos en el gateway `10.20.11.245`). Probar uno de cada clúster.
- [ ] **Imágenes cargadas y validadas** en la página **Imágenes** (nota (*) del Anexo):
  `ubuntu-24.04-minimal-cloudimg-amd64` y `focal-server-cloudimg-amd64` (Ubuntu 20.04). ⚠️ Confirmar que la de
  Ubuntu 20.04 también está en **Glance** (Horizon → Imágenes), no solo en el almacén Linux.
- [ ] **Limpiar los slices de prueba.** El monitoreo del 04/12 muestra VMs vivas: 1 VM en cada server2–4 y 4 VMs en
  OpenStack (3 en worker1 y 1 en worker2). El paso 3 pide **solo** sus VMs, y el disco es el recurso escaso: borrar
  desde **Slices** todo lo que no sea del paso 3.
- [ ] Anotar el **rango de la VPN** con el que entran las laptops (en las pruebas fue `10.8.0.0/24`). Se usa en la regla
  SSH de VM4 y VM5 (paso 8).
- [ ] Pestañas de respaldo abiertas (plan B): MS-23, MS-27, MS-29, MS-30, MS-33 y MS-34 en `docs/evidencias/F2/`.

### 0.2 Reparto de roles (completar)

| Rol | Responsable | Qué hace |
|---|---|---|
| Presentador | ______ | Narra; maneja la web (editor, slices, recursos, vista previa del placement) |
| Consolas | ______ | VNC (botón **Consola**), `stress-ng`, `tcpdump`, `ping`, SSH a las VMs |
| Infraestructura | ______ | Horizon y `ps` de QEMU en servers y workers |
| Monitoreo | ______ | Grafana y la página **Recursos** en una segunda pantalla |

### 0.3 Los dos riesgos que cambian el orden de la demo

1. **Disco en OpenStack (pasos 3 → 11).** Cada worker tiene **9 GB** de disco. Lo simulé con el algoritmo real:
   - Con las 3 VMs del paso 3 (4 GB cada una), quedan 15 GB libres y el Anexo pide 21 GB
     (4 × Ubuntu 24.04 de 4 GB + 2 × Ubuntu 20.04 de 2,5 GB). **El placement rechazará el Anexo** con
     «disco insuficiente: se piden 21,0 GB y quedan 15,0 GB libres».
   - Eso **no es un fallo, es R4** («rechaza cuando no hay recursos, indicando la razón»). Se aprovecha en los
     pasos 7 y 13. Luego se pide permiso al JP para borrar las VMs del paso 3, y se despliega.
   - Con OpenStack vacío, el plan simulado es: worker1 = vm2, vm3, vm6 · worker2 = vm1, vm4 · worker3 = vm5 (Z = 3).
     El disco obliga a usar los tres workers.
2. **Disco en Linux (paso 3).** Una VM Ubuntu 24.04 de 4 GB necesita unos 7,5 GB libres reales: el disco de la VM,
   la imagen base de 3,5 GB y el margen de 2 GB. Dos de ellas en server2 casi seguro **no caben**.
   - ⚠️ Comprobarlo hoy con **Ver ubicación prevista** (sección 0.4).
   - Si no caben, el placement lo rechaza con el motivo, y eso es lo que se muestra.
   - Plan B para tener carga en Linux: el mismo paso 3 con Ubuntu 20.04 (2,5 GB) o con CirrOS, diciéndolo
     abiertamente.

### 0.4 Herramienta nueva: «Ver ubicación prevista»

En **Nuevo slice**, el botón **Ver ubicación prevista** calcula el plan con el monitoreo de ese momento, **sin
desplegar**. Muestra:

- en qué servidor queda cada VM y el valor de Z (cuántos servidores vacíos se abren);
- los servidores descartados y su motivo;
- lo que ya usa cada servidor (CPU real frente al límite del 85 %, vCPU, RAM y disco).

Es la forma de cumplir el paso 7: «explicar **antes** cómo se espera que se asignen las VMs». ⚠️ Probarlo hoy con
la sesión iniciada; se desplegó el 02/12 y aún no se usó en vivo.

---

## 1. Mapa de pasos del script frente a la rúbrica

| Paso | Qué evalúa | Rúbrica |
|---|---|---|
| 1 | VPN | — |
| 2 | Zona de disponibilidad | R4 diseño (zona, 10) · R4-I «VMs en la zona elegida» (10) |
| 3 | Despliegue inicial fijando servidores | R1B (capacidad por VM, servidor por VM) · R3-I |
| 4 | Carga con `stress-ng` | R4 diseño «cargas que no usan el 100 %» y «congestión» |
| 5 | Monitoreo asignado / usado | R4-I «lista recursos en ambas plataformas» (20) · R1B «consumo de recursos» · R4 diseño «monitoreo consistente» (15) |
| 6 | QEMU en workers | R3-I (Nova) |
| 7 | Explicar el placement antes | R4 diseño: función objetivo (20), slice completo (15), tiempo acotado (10) |
| 8 | Editor: crear en BD sin desplegar | R1B: agregar nodos y enlaces, grabar, capacidad por VM |
| 9 | Exportar y explicar el JSON | R1B «exportar topologías» |
| 10 | Importar | R1B «importar» y «crear slices a partir de topologías importadas» |
| 11 | Desplegar en OpenStack según el placement | R3-I «orquesta topologías» (30) · R4-I «asignación según el algoritmo» (50) |
| 12 | Horizon + QEMU | R3 «visualizar proyectos por usuario» · R3-I mínimos servicios |
| 13 | Errores y reintentos | R3 diseño «uso eficiente: paralelo, manejo de errores» (25) · R4-I «rechaza indicando la razón» (20) |
| 14 | Enlaces en Horizon | R3 «topologías capa 2» · R5 «VLANs, sin túneles ni self-service» (15) |
| 15 | VNC + VM4 switch + ARP / unicast | R1B «consola» · R5 aislamiento y capa 2 |
| 16 | Internet | R5 «salida a Internet» (15) |
| 17 | SSH desde fuera | R5 «acceso desde Internet» (20) |
| 18 | Borrar | R3-I «borrado de slices» (10) · R1B «borrar slices» |

---

## 2. Los pasos del script

### Paso 1 — Conexión a la VPN

- **Qué hacer:** importar `G05_TEL141_Exam.ovpn` en OpenVPN y conectar. Comprobar desde cmd que llega al gateway del
  grupo:
  ```bat
  ping 10.20.11.245
  ```
- **Qué se debe ver:** respuesta del gateway. Después, el túnel a la web (0.1).

### Paso 2 — Zona de disponibilidad con los servidores 2–4 ✅ (MS-30, MS-33)

- **Qué hacer y mostrar:**
  - **OpenStack:** Horizon → *Admin → Compute → Host Aggregates*. Mostrar el agregado con la zona **`zona-b`** y los
    hosts **worker1, worker2 y worker3**. En OpenStack, el «servidor 1» es el headnode, que no es compute (MS-30).
  - **Linux:** página **Recursos** de la web → server2, server3 y server4 aparecen en **`zona-b`**. server1 es la
    puerta de los slices (NAT, DHCP y SSH de entrada) y **no aloja VMs** (MS-33 §6).
- **Qué decir:** «La zona es un filtro duro del VM Placement: un servidor fuera de la zona pedida queda descartado
  aunque tenga recursos libres. Al crear el slice se elige la zona en el formulario».
- **Riesgo:** si el JP pide crear la zona en vivo en Horizon, sí se puede: agregado nuevo con zona y sus hosts. Se
  hizo así el 29/11.

### Paso 3 — Despliegue inicial en ambos clústeres 🟡 ⚠️ (disco)

**Qué pide:** Ubuntu 24.04 minimal, 1 GB de RAM y 1 vCPU, **solo** estas VMs:

| Clúster | Servidor | VMs |
|---|---|---|
| Linux | server2 | 2 VMs |
| Linux | server3 | 1 VM |
| Linux | server4 | libre |
| OpenStack | worker1 | 2 VMs |
| OpenStack | worker2 | 1 VM |
| OpenStack | worker3 | libre |

- **Qué hacer (antes de la demo, como sugiere el script):** en **Topologías**, crear un borrador por clúster.
  1. Elegir el clúster (Linux u OpenStack).
  2. Agregar 3 VMs conectadas en lineal. El editor no deja desplegar VMs sin conexión.
  3. En cada VM: imagen `ubuntu-24.04-minimal-cloudimg-amd64`, 1 vCPU, 1024 MB de RAM y **4 GB** de disco (la imagen
     mide 3,5 GiB; menos no arranca).
  4. **Servidor** de cada VM: server2, server2 y server3 (Linux); worker1, worker1 y worker2 (OpenStack).
  5. Guardar → **Desplegar como slice** → poner usuario y contraseña de las VMs (hacen falta para la consola y para
     `stress-ng`).
- **Qué decir:** «Aquí fijamos los servidores a propósito porque el script lo pide. El VM Placement **respeta las VMs
  fijadas** (comprueba que quepan y descuenta sus recursos), pero en el slice del Anexo no fijaremos nada».
- **Qué se debe ver:** en **Slices**, los dos slices en READY. En el detalle de cada uno, la columna **Servidor** con
  la ubicación pedida.
- **Riesgo / plan B:** en Linux probablemente no caben dos Ubuntu 24.04 en server2 (sección 0.3). El slice se
  rechaza con «disco insuficiente» y no se crea nada a medias. Mostrar ese rechazo y usar el plan B
  (Ubuntu 20.04 o CirrOS en Linux), explicándolo.

### Paso 4 — Carga al 80 % de RAM y cores 🟡 (MS-20)

- **Qué hacer:** **Consola** de cada VM del paso 3 (botón en el detalle del slice), entrar con el usuario del
  formulario y ejecutar:
  ```bash
  nproc
  stress-ng --cpu 1 --cpu-load 80 --vm 1 --vm-bytes 80% --vm-keep --timeout 5m --metrics-brief
  ```
  La imagen Ubuntu 24.04 minimal ya trae `stress-ng`. En otra imagen: `sudo apt-get install -y stress-ng`.
- **Qué decir:** «5 minutos, 80 % de CPU y 80 % de RAM. Con esto el monitoreo y el placement ven la carga real».
- **Ojo:** lanzar las 6 consolas rápido; los 5 minutos corren en paralelo con los pasos 5–7.

### Paso 5 — Monitoreo (asignado y usado), en ambos clústeres ✅ (MS-20, MS-27)

- **Qué hacer:**
  1. Web → **Recursos**: una tabla por clúster. Mostrar, por servidor, la zona, las VMs, las vCPU asignadas, la RAM y
     el disco comprometidos y la **CPU real**.
  2. Clic en un servidor (por ejemplo worker1) → **historial de la última hora**: la curva sube con `stress-ng`. Como
     administrador se ve también el uso por VM.
  3. Grafana → *G5 Capacidad*: CPU real, RAM y disco por servidor (método USE).
- **Qué se debe ver (evidencia del paso 3):**
  - worker1 con 2 VMs y 2 vCPU, worker2 con 1, worker3 con 0;
  - server2 con 2 VMs, server3 con 1, server4 con 0;
  - la CPU real subiendo hacia unos 0,8 CPU por VM estresada.
- **Qué decir:** «Asignado sale del registro transaccional: las reservas de G5 en Linux y Nova en OpenStack. Usado sale
  de la medición. En Linux la mide nuestro agente en cada servidor. En OpenStack es la mayor entre la carga del
  compute y la CPU medida de cada VM con los diagnósticos de Nova. Las dos alimentan al VM Placement».

### Paso 6 — Procesos QEMU en cada worker de OpenStack 🟡 ⚠️

- **Qué hacer** (desde cmd, una ventana por worker):
  ```bat
  ssh -p 5822 USUARIO@10.20.11.245
  ```
  Usar 5823 para worker2 y 5824 para worker3. Dentro del worker:
  ```bash
  ps -eo pid,etime,args | grep [q]emu | grep -o "guest=instance-[0-9a-f]*\|-uuid [0-9a-f-]*"
  ```
- **Qué se debe ver:** 2 procesos en worker1, 1 en worker2 y ninguno en worker3. El `-uuid` coincide con el ID de la
  instancia en Horizon.
- ⚠️ **Confirmar hoy** el usuario de SSH de los workers. Los agentes G5 se instalaron allí con sudo, así que el acceso
  existe.

### Paso 7 — Explicar ANTES cómo se asignarán las VMs ✅ (MS-17, MS-30)

**Qué decir (1–2 min):**

- **Algoritmo:** BCDP v2 (*Bin-Centric Dot-Product*).
- **Objetivo:** minimizar Z, el número de servidores **vacíos** que el slice obliga a usar. Se consolida para
  conservar servidores libres y evitar la fragmentación.
- **Restricciones en 4 dimensiones** (`uso previo + VMs nuevas ≤ capacidad`):
  - vCPU nominal: 2 por núcleo (sobreasignación controlada);
  - **CPU real ≤ 85 % de los núcleos** (340 centésimas en un servidor de 4 núcleos);
  - RAM sin sobreasignar;
  - disco sin sobreasignar.
  - Las VMs nuevas se cuentan al 100 % de sus vCPU (peor caso). Las existentes, por lo que consumen de verdad.
- **Filtros duros:** zona, servidor sano y telemetría de menos de 15 s.
- **Slice completo:** todo o nada. El tiempo está acotado (1 s; `PLANNING_TIMEOUT`).
- **Planes recientes:** un registro de 90 s suma los slices recién admitidos, cuyo uso aún no se ve en la medición
  porque las VMs todavía arrancan.

**Qué hacer:** **Nuevo slice** → la topología que se va a desplegar → proveedor OpenStack, zona `zona-b` → **Ver
ubicación prevista**.

- **Predicción con las VMs del paso 3 vivas:** el Anexo **no cabe por disco** («se piden 21,0 GB y quedan 15,0 GB
  libres»). Mostrarlo en el panel. Esto se enlaza con el paso 13.
- **Demostración de que reacciona a la carga** (opcional, 1 min, con la topología predefinida *lineal* de 3 VMs
  CirrOS):
  - en reposo: las 3 van a worker2 (ya ocupado, Z = 0);
  - durante el `stress-ng`: worker2 ya no admite las 3 por CPU real y una pasa a worker1.
  - Así se ve que **no está hardcodeado**: la misma petición cambia de servidor según la medición.
- **Después**, con permiso del JP, borrar los slices del paso 3, volver a pulsar **Ver ubicación prevista** y predecir
  el plan del paso 11. Con OpenStack vacío, la simulación da worker1 = vm2, vm3, vm6 · worker2 = vm1, vm4 ·
  worker3 = vm5. Decir lo que muestre el panel en ese momento.

### Paso 8 — Crear el slice del Anexo 1 en el editor, sin desplegar ✅ (MS-08)

- **Qué hacer:** **Topologías** → nueva topología → clúster **OpenStack** → nombre **`Ex2_G05_test`**.
  1. **+ VM** seis veces (vm1…vm6). En cada una:

     | VM | Imagen | vCPU | RAM | Disco |
     |---|---|---|---|---|
     | vm1, vm3, vm4, vm5 | `ubuntu-24.04-minimal-cloudimg-amd64` | 1 | 512 MB | 4 GB* |
     | vm2, vm6 | `focal-server-cloudimg-amd64` (Ubuntu 20.04) | 1 | 512 MB | 2,5 GB |

     \* El Anexo pide 2,5 GB, pero la imagen 24.04 mide 3,5 GiB y Nova rechaza un disco menor. Decirlo.
  2. **Enlaces:** vm1–vm2, vm2–vm3, vm3–vm4, vm4–vm1 y vm4–vm5, vm5–vm6. Marcar **«Sin IP (enlace L2)»** en los tres
     enlaces de vm4 (vm1–vm4, vm3–vm4 y vm4–vm5): sus IP se ponen a mano en el paso 15c.
  3. **Salida a Internet** en vm4 y vm5.
  4. **Reglas de entrada** de vm4 y vm5: TCP 22 desde el rango de la VPN (por ejemplo `10.8.0.0/24`), para el paso 17.
     En vm5, además, ICMP desde `10.100.10.0/24`, para que reciba el ping del paso 15e. Una VM nueva bloquea todo lo
     entrante por defecto.
  5. **No** fijar servidor en ninguna VM: decide el placement.
  6. **Guardar.** No desplegar.
- **Atajo / plan B:** importar `templates/ex2-vm4-ovs.topology.json` y corregirla. Esa plantilla tiene CirrOS en vm2 y
  vm6, 1024 MB y el origen SSH `192.0.2.10/32`, que hay que cambiar.
- **Qué decir:** «El borrador queda guardado en la base de datos del topology-manager, sin recursos creados. Se puede
  reabrir y editar».

### Paso 9 — Exportar y explicar los parámetros ✅

- **Qué hacer:** en el editor, **Exportar JSON**. Se descarga `Ex2_G05_test.topology.json`. Mostrarlo ordenado desde
  cmd:
  ```bat
  python -m json.tool "%USERPROFILE%\Downloads\Ex2_G05_test.topology.json"
  ```
- **Qué explicar de cada campo:**

  | Campo | Significado |
  |---|---|
  | `schema_version` | Versión del formato (1); permite validar y migrar |
  | `name`, `description` | Nombre de la topología y nota libre |
  | `cluster` | `openstack` o `linux`: dónde se podrá desplegar |
  | `nodes[]` | Las VMs |
  | `nodes[].id` | Nombre de la VM (vm1…) |
  | `image`, `vcpus`, `memory_mb`, `disk_gb` | Imagen y capacidad de la VM (el *flavor*) |
  | `internet` | Si la VM tiene salida a Internet (NIC adicional) |
  | `host` | Servidor fijado a mano (vacío: decide el placement) |
  | `inbound_rules` / `outbound_rules` | Reglas de seguridad por VM: `protocol`, `cidr`, `port_min`/`port_max` |
  | `position` | Posición en el lienzo |
  | `segments[]` | Los enlaces |
  | `segments[].kind` | `link`: punto a punto entre 2 VMs; `bus`: N VMs |
  | `segments[].members` | VMs que une el enlace |
  | `segments[].addressed` | `false` = enlace sin IP (L2 puro, puertos del switch VM4) |

  Al desplegar, cada `link` se convierte en **su propia red y VLAN** (Neutron en OpenStack; dot1q en Linux).

### Paso 10 — Importar como `Ex2_G05_test_2` ✅ (MS-08)

- **Qué hacer:** **Topologías** → **Importar JSON** → elegir el archivo exportado → **Renombrar** a **`Ex2_G05_test_2`**
  → **Guardar**.
- **Qué se debe ver:** las dos topologías en la lista de **Topologías**, con el mismo contenido.

### Paso 11 — Desplegar `Ex2_G05_test_2` en OpenStack según el placement ✅ (MS-23, MS-34)

- **Qué hacer:**
  1. **Nuevo slice** → *Mis topologías* → `Ex2_G05_test_2`. Nombre del slice `Ex2_G05_test_2`, zona `zona-b`, usuario
     y contraseña de las VMs Ubuntu.
  2. **Ver ubicación prevista** y leer el plan en voz alta (confirma lo dicho en el paso 7).
  3. **Desplegar slice.**
- **Qué se debe ver:** el detalle del slice con el **Historial del slice** en vivo:
  - `OS_PLACED vm1@workerX…`: el plan del placement;
  - `OS_PARALLEL 6 VMs en N s`: creación en paralelo;
  - `OS_SCOPE` y `OS_MAC_ALIAS`: la red;
  - `SSH vm4 → 10.20.11.245:22xx`;
  - y al final **Listo** (READY).

  La columna **Servidor** de la tabla de VMs debe coincidir con la predicción.

### Paso 12 — Horizon y QEMU por worker ✅ / 🟡

- **Qué hacer:**
  - **Horizon → Identity → Projects:** hay un **proyecto Keystone por slice**, con el nombre del slice y la
    descripción `G5 slice id=<id>` (el mismo ID que muestra la web).
  - **Admin → Compute → Instances:** filtrar por el proyecto. La columna **Host** muestra cada VM en el worker que
    eligió el placement.
  - Repetir los comandos `ps` del paso 6 en worker1–3.
- **Qué decir:** «Nova obedece el host elegido: le pasamos la zona y el host (`zona-b:workerX`). No dejamos que el
  scheduler de Nova decida».

### Paso 13 — Manejo de errores y reintentos ✅

Hay tres cosas que mostrar (al menos una en vivo):

1. **Rechazo con motivo (R4):** el intento de desplegar el Anexo con el paso 3 vivo. El placement devuelve
   «Sin recursos para el slice: disco insuficiente…» en la web, **antes de crear nada**. En Grafana o Prometheus sube
   `g5_placement_decisions_total{status="HEURISTIC_NO_PLAN"}`. Plan B:
   `templates/os-rechazo-sin-recursos.topology.json` (MS-27).
2. **Reintentos:**
   - El slice-manager vuelve a planificar hasta 3 veces si la reserva atómica falla porque otro slice ganó el hueco
     (concurrencia).
   - El motor del platform-manager reintenta las llamadas a las APIs de OpenStack.
   - En modo **Automático**, si una plataforma rechaza el slice, se prueba la otra.
3. **Compensación:** si una VM falla a mitad del despliegue, se deshace lo creado y el slice queda `FAILED_CLEANED`,
   sin recursos huérfanos. Se ve en el **Historial del slice** (`FAILED` → `CLEANED`).

- **Qué decir:** «Todo o nada: nunca queda un slice a medias. La razón del fallo se ve en la web, en los logs y en las
  alertas (*SliceFallido*)».

### Paso 14 — Enlaces punto a punto en Horizon ✅ (MS-23, MS-27)

- **Qué hacer:** Horizon → proyecto del slice → **Network → Network Topology** y **Networks**.
- **Qué se debe ver:** una red por enlace (`g5-<id>-l12`, `-l23`, …), cada una con sus 2 puertos. Más la red de
  Internet de vm4 y vm5.
- **Qué decir:** «Una VLAN de proveedor por enlace (modelo `per_link`, como en el LAB5). No usamos redes self-service
  ni túneles; la conmutación la hace el OVS central del clúster (ovs2). El broadcast de cada enlace solo llega a los
  workers que alojan ese enlace».

### Paso 15 — Capa 2: VNC, VM4 como switch, ARP y unicast ✅ (MS-23, MS-28, MS-34)

**15a — VNC a todas las VMs.** Botón **Consola** de cada VM en el detalle del slice. Abre noVNC en una pestaña con un
token temporal (R1B «tokens para la consola»).

**15b — VM4 como OVS con sus 3 interfaces de datos, sin IP y sin la de Internet.** En la consola de vm4:

```bash
ip -4 route                      # la NIC de la ruta por defecto es la de INTERNET: NO se toca
ip -br link                      # las otras 3 NIC son las de datos
sudo apt-get update && sudo apt-get install -y openvswitch-switch   # vm4 tiene Internet
sudo ovs-vsctl add-br br0
sudo ovs-vsctl add-port br0 <nic1>
sudo ovs-vsctl add-port br0 <nic2>
sudo ovs-vsctl add-port br0 <nic3>
sudo ip link set <nic1> up; sudo ip link set <nic2> up; sudo ip link set <nic3> up; sudo ip link set br0 up
sudo ovs-vsctl show
ip -br addr                      # las 3 NIC de datos sin IPv4
```

> ⚠️ **Penalización de 2 puntos por miembro** si la NIC de Internet entra al bridge. Identificarla **antes** con
> `ip -4 route`.

**15c — IP en vm1, vm3 y vm5** (la interfaz que va hacia vm4 es la que **no** tiene IP; comprobarlo con `ip -br addr`):

```bash
sudo ip addr add 10.100.10.1/24 dev <nic>     # vm1
sudo ip addr add 10.100.10.3/24 dev <nic>     # vm3
sudo ip addr add 10.100.10.5/24 dev <nic>     # vm5
```

**15d — `tcpdump` en vm3 y vm5**, sobre la interfaz hacia vm4:

```bash
sudo tcpdump -en -i <nic>
```

**15e — Desde vm1:**

```bash
sudo ping -c3 10.100.10.5
```

- **Qué se debe ver:**
  - vm3 y vm5 reciben el primer **ARP (broadcast)**;
  - **solo vm5** recibe los 3 ICMP;
  - vm1 recibe 3 respuestas.
- **Si sobra tiempo** (para mostrar que no se pierden tramas): `sudo ping -c 100 -i 0.2 10.100.10.5` debe dar
  0 % de pérdida.
- **Qué decir:** «Entre VMs de workers distintos el tráfico va por la VLAN del enlace a través de ovs2. Usamos alias de
  MAC por OpenFlow para que el switch físico no confunda las MAC entre VLAN (el problema que reportamos al JP), sin
  túneles».

### Paso 16 — Salida a Internet desde vm4 y vm5 ✅ (MS-26, MS-34)

- **Qué hacer:** en la consola de vm4 y de vm5: `ping -c3 8.8.8.8`. Si piden DNS: `ping -c3 google.com`.
- **Qué decir:** «Solo las VMs marcadas con Internet reciben esa NIC. En vm4 esa NIC queda **fuera** del switch».

### Paso 17 — SSH desde fuera a vm4 y vm5 ✅ (MS-29, MS-33, MS-34)

- **Qué hacer:** el **Historial del slice** muestra la línea `SSH vm4 → 10.20.11.245:22xx` (y la de vm5). Desde la
  laptop con VPN, en cmd:
  ```bat
  ssh -p 2200 USUARIO_VM@10.20.11.245
  ```
  Usar el puerto que diga el historial para cada VM.
- **Qué decir:** «Solo se publica la VM que tiene Internet **y** una regla de entrada TCP 22 desde ese origen
  (DNAT en el gateway del grupo). Desde otro origen se rechaza».
- **Aviso esperado:** si sale «REMOTE HOST IDENTIFICATION HAS CHANGED» (otra VM en el mismo puerto), limpiar la llave
  y repetir:
  ```bat
  ssh-keygen -R "[10.20.11.245]:2200"
  ```

### Paso 18 — Borrar el slice y mostrar QEMU ✅

- **Qué hacer:** detalle del slice → **Borrar slice** → confirmar. Seguir el historial hasta **Borrado**. Luego:
  - Horizon: el proyecto y sus redes desaparecieron;
  - `ps` en worker1–3 (paso 6): ya no está ningún QEMU del slice;
  - **Recursos**: los servidores vuelven a sus valores anteriores.
- **Qué decir:** «El borrado también es transaccional: VMs, puertos, redes, VLAN del switch central y la regla DNAT de
  SSH».

---

## 3. Si el JP pregunta (respuestas cortas)

| Pregunta | Respuesta |
|---|---|
| ¿Por qué BCDP v2 y no otro algoritmo? | Comparado con el óptimo de CP-SAT en 360 instancias (6–240 VMs), con la doble pasada desplegada: sin plan en 6/360 frente a 226/360 de BFD; como máximo 1 servidor de más; en el tamaño del clúster, óptimo en 38/38 (igual que BFD). ~280 ms de media con 240 VMs, nunca más de 1 s. BCDP gana cuando el problema crece. Detalle: `docs/evidencias/benchmark_placement/INTERPRETACION.md` y `DOBLE_PASADA.md` |
| ¿Cómo reacciona al estrés? | Por la restricción de CPU real al 85 %: si un servidor la supera, deja de recibir VMs. La medición llega del monitoreo |
| ¿Y las VMs que hoy consumen poco pero luego suben? | Las nuevas se cuentan al 100 %; el tope de 2 vCPU por núcleo acota la sobreasignación; el registro de 90 s cubre las que aún arrancan |
| ¿Mueve VMs ya desplegadas? | No. Solo planifica las nuevas; no hay migración en vivo |
| ¿Por qué 4 GB y no 2,5 GB? | La imagen Ubuntu 24.04 mide 3,5 GiB; un disco menor no arranca |
| ¿Cómo se ve por usuario en Horizon? | Un proyecto Keystone por slice, con el nombre del slice y su ID en la descripción |
| ¿Independiente de la infraestructura? | La misma topología del editor se despliega en Linux u OpenStack: cambia el driver, no el modelo. Modo **Automático**: el placement elige la plataforma |
| ¿Observabilidad? | Prometheus, Grafana y Alertmanager integrados (Alertas y Auditoría en la web, tipo CloudTrail) |

---

## 4. Lo que hay que decir con honestidad

- **Disco:** con 9 GB por worker, el paso 3 y el Anexo no caben juntos en OpenStack. El placement lo detecta y lo
  rechaza con el motivo. Hace falta borrar el paso 3 antes del paso 11.
- **Linux con Ubuntu 24.04:** depende del disco real de cada servidor (verificarlo hoy).
- **2,5 GB → 4 GB** en las VMs Ubuntu 24.04.
- **Afinidad, anti-afinidad y perfil p95 por VM:** se probaron en el script del LAB7, pero **no** están en el servicio
  desplegado.

---

## 5. Ensayo de hoy (marcar)

- [ ] Limpiar los slices de prueba (sección 0.1).
- [ ] Paso 3 en OpenStack (2 + 1 + 0) y en Linux. Anotar si Linux rechaza por disco: ______
- [ ] Paso 4 + paso 5: la CPU real de los workers sube en **Recursos**.
- [ ] Paso 6: SSH a worker1–3 y el `ps`. Usuario: ______
- [ ] **Ver ubicación prevista**: con el paso 3 vivo (debe rechazar por disco) y, opcionalmente, *lineal* de 3 CirrOS
      en reposo y bajo estrés.
- [ ] Pasos 8 → 18 completos, cronometrando. Tiempo total: ______
- [ ] Borrar todo al final y dejar **Alertas** en 0.
- [ ] Pasos que fallaron y qué se hizo: ____________________________________

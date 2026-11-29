# MS-30 — Zona de disponibilidad elegida por el usuario en OpenStack (R4-I-04)

- **Fecha:** 29/11/2026. Ejecutó el usuario desde Horizon (como admin) y desde la web del orquestador.
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (80a844e). No hubo cambios de código: las zonas ya estaban
  soportadas de punta a punta.
- **Slice:** `lineal-3vm-paralelo` (664189fe…), plantilla `templates/os-lineal-3vm-paralelo.topology.json`: 3 CirrOS sin
  servidor fijo.

## 1. Zona creada (guion del Ex2, paso 2)

El guion pide: *«Definir un availability zone que agrupe a los servers [2-4], es decir, excluyendo al server 1 (que
podría estar siendo usado como HeadNode o no)»*.

En OpenStack, las cuatro máquinas del grupo son el headnode (5821) y worker1–3 (5822–5824). Por eso los servers 2–4
son **worker1, worker2 y worker3**, y el server 1 es el headnode, que no es compute.

- El usuario creó en Horizon un agregado de hosts con la zona de disponibilidad **`zona-b`** y los hosts worker1,
  worker2 y worker3.
- **Ajuste:** la primera versión se llamaba `zona b`, con un espacio, y el orquestador solo acepta nombres de zona con
  letras, números, `-`, `_` y `.`. Se renombró desde Horizon.
- **Comprobación en el monitoreo** (última muestra, 29/11): `worker1 → zona-b`, `worker2 → zona-b`, `worker3 → zona-b`.
  El platform-manager lee la zona de cada host desde los agregados de Nova.

## 2. Cómo se respeta la zona

1. **Web («Nuevo slice»):** el usuario elige la zona; la lista sale de los hosts que informa el monitoreo.
2. **VM Placement:** descarta los servidores de otras zonas, con el motivo «fuera de la zona X». Si la zona no tiene
   servidores, rechaza con «no hay servidores candidatos en la zona X».
3. **Plan:** cada VM recibe `host` y `zone`.
4. **Driver OpenStack:** crea la instancia con `availability_zone = "<zona>:<host>"`. Nova solo acepta esa combinación
   si el host pertenece a esa zona.

## 3. Resultado (horas locales, UTC−5)

| Hora | Evento |
|---|---|
| 8:44:46 | Solicitud aceptada (slice-manager) |
| 8:44:52 | `server vm1`, `server vm2`, `server vm3` creados |
| 8:45:06 | **Ubicación de VMs: `vm1@worker1, vm2@worker1, vm3@worker1`** |
| 8:45:06 | `OS_PARALLEL 3 VMs en 16.3 s, hasta 3 en paralelo` |
| 8:45:09 | `OS_SCOPE l12: worker1; l23: worker1` · Listo |

- **Plan registrado en el platform-manager:** `vm1, vm2 y vm3 → host worker1, zone zona-b`.
- **Horizon (Administrador → Instancias):** las 3 instancias del proyecto `lineal-3vm-paralelo` aparecen activas en el
  host worker1.
- **Por qué quedaron las tres en worker1:** BCDP v2 ocupa la menor cantidad de servidores vacíos. worker1 ya alojaba
  VMs del slice de la demo y tenía capacidad, así que worker2 y worker3 quedaron libres. Esto también ilustra
  R4-D-05: el slice se ubica como un todo.

Captura del detalle de la instancia en Horizon («Zona de disponibilidad: zona-b»), tomada por el usuario:
[`MS-30_zona_horizon.png`](MS-30_zona_horizon.png). El slice se borró al terminar.

La web solo ofrece zonas que tienen hosts, así que desde ella no se puede pedir una zona vacía. Por la API, el VM
Placement la rechaza con «no hay servidores candidatos en la zona X». `scripts/prueba_zona.py` sirve para mostrarlo;
no se ejecutó porque no se consideró necesario.

## 4. Pendiente

- **Linux (paso 2 con server2–4):** se configura con `"zone"` en los workers de `cluster.json`. Antes hay que resolver
  el rol de server4, que hoy es la puerta a Internet; queda para la etapa de Linux.

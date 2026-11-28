# MS-27 — Paralelismo (R3-I-04), Horizon (R3-I-06), rechazo con motivo (R4-I-03), recursos (R4-I-01) y DNS (R5-I-04)

- **Fecha:** 28/11/2026. Ejecutó el usuario desde la web, Horizon y la consola de la VM `d`.
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (132b4d9).
- **Capturas:** tomadas y guardadas por el usuario en esta carpeta.

## 1. R3-I-04: creación de VMs en paralelo

Slice `lineal-3vm-paralelo` (40c8ff40…), plantilla `templates/os-lineal-3vm-paralelo.topology.json`: 3 CirrOS
sin servidor fijo.

| Hora (UTC) | Evento |
|---|---|
| 23:13:24 | `ACCEPTED` |
| 23:13:42 | `OS_PLACED vm1@worker1, vm2@worker2, vm3@worker3` (decisión del VM Placement) |
| 23:13:42 | **`OS_PARALLEL 3 VMs en 13.8 s, hasta 3 en paralelo`** |
| 23:13:43 | `OS_SCOPE l12: worker1+worker2; l23: worker2+worker3` |
| 23:13:43 | `READY` |
| 23:27:25 | `DELETED` (borrado por el usuario al terminar) |

Las 3 VMs tardaron 13,8 s en total, lo mismo que una sola VM en otras pruebas (1 VM en 8,9–10,3 s en MS-24; 2 VMs en
15,2 s en MS-25): Nova las construyó a la vez.

Captura: [`MS-27_paralelo_historial.png`](MS-27_paralelo_historial.png)

## 2. R3-I-06: el slice en Horizon

El proyecto `lineal-3vm-paralelo` (un proyecto Keystone por slice) muestra las 3 instancias activas y su topología de
dos redes punto a punto.

Capturas: [`MS-27_horizon_instances.png`](MS-27_horizon_instances.png),
[`MS-27_horizon_topologia.png`](MS-27_horizon_topologia.png)

## 3. R4-I-03: rechazo cuando no hay recursos

Plantilla `templates/os-rechazo-sin-recursos.topology.json`: 6 VMs de 2 vCPU, 2 GB de RAM y 4 GB de disco
(12 GB de RAM en total frente a 3 workers de ~3,9 GB). La web mostró el rechazo del VM Placement con el motivo y no se
creó el slice (no figura en la base del platform-manager).

Captura: [`MS-27_rechazo.png`](MS-27_rechazo.png)

## 4. R4-I-01: recursos de ambas plataformas

La página **Recursos** lista los servidores Linux (server1–3) y los workers de OpenStack (worker1–3) con capacidad,
uso y salud. Comprobado también en el monitoreo (muestra de hace 1 s, 28/11): 3 hosts Linux con CPU real y disco
libre, y 3 hipervisores Nova.

Captura: [`MS-27_recursos.png`](MS-27_recursos.png)

## 5. R5-I-04: ruta por defecto y DNS en la VM `d`

Complementa MS-26: `ip route` con la ruta por defecto por 10.60.10.1 y `ping google.com` con respuesta.

Captura: [`MS-27_d_route_dns.png`](MS-27_d_route_dns.png)

# MS-35 — El VM Placement decide con la CPU real (R4-D-03) y cuenta lo recién admitido (R4-D-04)

- **Fecha:** 05/12/2026, 21:37–22:03 (Lima). Ejecutaron César (web, vista previa y slices de prueba) y el grupo
  (consola de la VM con `stress-ng`).
- **Despliegue:** g5-app con `os-red-por-enlace` tras fusionar los PR #1–#3 (21:29): BCDP v2 en doble pasada y motivos
  de rechazo con unidades (visibles en las vistas previas de esta prueba).
- **Escenario:** el del paso 3 del guion del Ex2 (`carga-OS`: n1, n2 en worker1 y n3 en worker2, Ubuntu 24.04 de
  1 vCPU / 1 GB / 4 GB; worker3 libre). Ninguna prueba se desplegó: se usó **Ver ubicación prevista**, que no reserva.

## 1. R4-D-03: una VM ociosa no consume CPU; una cargada, sí

Slice de prueba (solo vista previa): Lineal de 3 VMs CirrOS «Pequeña» (1 vCPU c/u → 3,00 núcleos de CPU real
pedidos), OpenStack, zona-b. Límite de CPU real por worker: 85 % × 4 núcleos = 3,40.

| Momento | CPU real de worker2 | vCPU de worker2 | Plan del VM Placement |
|---|---|---|---|
| 21:53:34 — n3 ociosa | 0,01 / 3,40 | 1 / 8 | **n1, n2, n3 → worker2** (Z = 0) |
| 22:03:03 — n3 con `stress-ng --cpu 1 --cpu-load 80 --vm 1 --vm-bytes 80% --vm-keep --timeout 5m` | **1,03** / 3,40 | 1 / 8 | **n1, n2 → worker2; n3 → worker1** (Z = 0) |

- Las vCPU asignadas de worker2 no cambian (1 de 8); lo único que cambia es el uso real medido. Con 1,03 + 3,00 =
  4,03 > 3,40 las tres ya no caben en worker2 y la tercera pasa a worker1 (que tenía 0,04 de CPU real y espacio).
- La sobreasignación nominal 2:1 permite compartir núcleos entre VMs que no usan el 100 %; el tope del 85 % sobre la
  CPU **real** impide que un host cargado reciba más.
- La CPU real de OpenStack es el máximo entre la carga de 1 min del compute y la CPU medida de las VMs de G5
  (diagnósticos de Nova).

## 2. R4-D-04: asignaciones recientes que el monitoreo aún no ve

A las 21:37 se desplegó un slice de 2 VMs Ubuntu (`d03-estres`, borrado a las 21:52). En las vistas previas
siguientes:

| Hora | worker3 según el placement | Motivo |
|---|---|---|
| 21:38:47 – 21:39:48 | CPU real 2,00, vCPU 2/8, disco 8,0/9,0 GB (y worker2 en 12,0/9,0 GB) | El registro de planes de los últimos 90 s suma la VM recién admitida aunque Nova o el monitoreo todavía no la reflejan (conservador: puede contarse dos veces) |
| 21:40:03 | CPU real 0,34, vCPU 1/8, disco 4,0/9,0 GB | Pasados los 90 s, quedan solo los datos del monitoreo |

Mientras duró el registro, un slice que no cabía con esa cuenta conservadora se rechazó con «disco insuficiente: se
piden 3,0 GB y quedan 2,0 GB libres»; un minuto después el mismo pedido sí tenía plan.

## 3. Replanificación al desplegar

La vista previa de 21:33 ubicaba las 2 VMs de `d03-estres` juntas en worker2. Entre la vista previa y el despliegue
(21:37) el grupo creó `carga-OS`; al desplegar, el Slice Manager volvió a planificar con datos frescos y el plan real
fue n1 → worker2, n2 → worker3. La vista previa lo advierte: «al desplegar se vuelve a planificar».

## Estado final

`d03-estres` borrado («Eliminación confirmada en todos los destinos; reservas liberadas»). El clúster quedó como pide
el paso 3: worker1 2 VMs, worker2 1 VM, worker3 libre; server2 2 VMs, server3 1 VM, server4 libre (en Linux, Alpine
512 MB por falta de disco para Ubuntu 24.04).

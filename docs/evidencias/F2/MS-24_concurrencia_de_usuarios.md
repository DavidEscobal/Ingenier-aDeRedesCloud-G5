# MS-24 — Concurrencia de usuarios (R1B-I-02)

- **Fecha:** 28/11/2026. Ejecutó el usuario con `scripts/prueba_concurrencia.py` por el gateway
  (`http://localhost:18080/api`, túnel al app server).
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (8f0f8dd) en platform-manager, slice-manager, gateway y web.
- **Usuarios:** prof1 y prof2, profesores del curso TEL141. Cada uno con su propio token.

## Prueba

Los dos usuarios piden **en el mismo instante** un slice OpenStack de una VM CirrOS (los hilos salen juntos desde
una barrera). El script espera a que ambos lleguen a un estado final y luego los borra.

## Salida del script

```
prof1      HTTP 202 en 0.30 s  a5ab5b8594c8447787d10b065cecd97b
prof2      HTTP 202 en 0.45 s  55f0a93d58b44a9d8bc7453ed745c6a1

prof1      READY    en  16.6 s  vm1@worker2
prof2      READY    en  19.8 s  vm1@worker1
prof1      borrado pedido: HTTP 202
prof2      borrado pedido: HTTP 202
```

## Eventos del platform-manager (hora del contenedor)

| Slice | ACCEPTED | OS_PLACED | OS_PARALLEL | READY | DELETED |
|---|---|---|---|---|---|
| conc-prof1 | 14:46:32.25 | 14:46:44 (vm1@worker2) | 1 VM en 8,9 s | 14:46:47 | 14:47:06 |
| conc-prof2 | 14:46:32.38 | 14:46:46 (vm1@worker1) | 1 VM en 10,3 s | 14:46:49 | 14:47:06 |

## Qué demuestra

- **Admisión concurrente:** las dos solicitudes se aceptaron con 0,13 s de diferencia, cada una con su propio
  slice y su propio proyecto OpenStack.
- **Ejecución en paralelo:** los dos despliegues corrieron a la vez (de 14:46:32 a 14:46:49), no uno detrás del otro.
- **Sin doble asignación:** el VM Placement puso cada VM en un worker distinto. El registro de planes recientes cuenta
  la VM del primer plan antes de que el monitoreo la vea.
- **Aislamiento:** cada profesor ve y borra solo su slice (las pruebas automáticas `tests/app/test_slices.py`
  cubren además el 404 para slices ajenos).
- **Limpieza:** ambos slices terminaron en `DELETED`.

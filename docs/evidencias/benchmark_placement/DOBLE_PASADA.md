# BCDP v2 en doble pasada: efecto medido

Cambio en `services/vm-placement/src/g5_placement/engine.py` (`bcdp_v2`): el núcleo se ejecuta con refinamiento y
sin él, y se conserva el plan con menor Z (empate: el refinado). Si la segunda pasada agota el plazo de 1 s, se
devuelve la primera. Sigue siendo una heurística pura (no hay solver).

Motivo: el refinamiento intercambia una VM grande por dos pequeñas para llenar mejor un host; en instancias del
tamaño del clúster la grande podía quedar sin destino por CPU real (rechazo de un slice que cabía, `vnrt-17`) o
abrir un host de más (`vnrt-41`). Ambas quedan como pruebas de regresión en `tests/app/test_placement.py`.

Medición sobre las mismas 420 instancias de `RESUMEN.md` (óptimos de CP-SAT ya certificados en esa corrida):

| | Una pasada (a9a1d92) | Doble pasada |
|---|---|---|
| Generador: sin plan en factibles (360) | 7 | 6 |
| Generador: igual al óptimo (259 certificados) | 235 | 236 |
| Tamaño del clúster: sin plan en factibles (38) | 1 | **0** |
| Tamaño del clúster: igual al óptimo (38) | 36 | **38** |
| Instancias donde empeora Z | — | 0 |
| Tiempo con 240 VMs: media / máximo | 192 / 344 ms | 283 / 408 ms |
| Tiempo con 500 VMs | ~570 ms | ~880 ms |
| Timeouts con el límite de 1 s (420 instancias) | 0 | 0 |

Costo: ~45 % más de tiempo en los slices grandes; el tamaño de slice que cabe en 1 s baja de ~600 a ~500 VMs
(medido con 2 núcleos). Para slices del tamaño del curso (≤ 20 VMs) el tiempo sigue por debajo de 10 ms.

# Benchmark del VM Placement: BCDP v2 frente a BFD y al óptimo (CP-SAT)

Generado por `tools/benchmark_placement/benchmark.py` con el código del servicio `vm-placement` (`g5_placement.engine`, sin cambios). Z = servidores vacíos que el slice empieza a usar (función objetivo).
Cada plan heurístico se comprobó con `engine.validar`; cada óptimo de CP-SAT también.

## 1. Instancias del generador de bcdp2.py (6–240 VMs, 3–40 servidores)

- Instancias: 360. CP-SAT: 259 con óptimo certificado, 101 solo factibles, 0 infactibles, 0 sin resolver en el límite.

| Métrica | BCDP v2 | BFD (HLD) |
|---|---|---|
| Sin plan en instancias factibles (360) | 7 (1.9 %) | 226 (62.8 %) |
| Igual al óptimo (sobre las 259 con óptimo) | 235 (90.7 %) | 27 (10.4 %) |
| Servidores de más frente al óptimo: promedio / peor caso (cuando hay plan) | 0.07 / 1 | 1.63 / 7 |
| Garantía: servidores de más como máximo (Z − cota inferior de CP-SAT): 0 / 1 / 2 o más | 235 / 80 / 38 | 27 / 30 / 77 |
| Con plan en ambos (134): BCDP mejor / igual / peor que BFD | 102 / 32 / 0 | |
| Sin plan en factibles sin margen (holgura 1,0) | 7 de 120 | 117 de 120 |

### Por tamaño (tiempos en ms; CP-SAT con límite de 3 s hasta 24 VMs, 8 s hasta 60 y 10 s más)

| VMs × servidores | Inst. | Óptimos | BCDP sin plan | BFD sin plan | BCDP = óptimo | BCDP ms (media / máx) | BFD ms (media) | CP-SAT ms (media / máx) | BCDP con límite 1 s: timeouts |
|---|---|---|---|---|---|---|---|---|---|
| 6 × 3 | 60 | 60 | 1 | 29 | 57 de 60 | 0.2 / 0.9 | 0.02 | 3 / 16 | 0 |
| 12 × 4 | 60 | 60 | 4 | 38 | 51 de 60 | 0.9 / 3.1 | 0.05 | 7 / 45 | 0 |
| 24 × 6 | 60 | 60 | 2 | 42 | 58 de 60 | 4.0 / 19.5 | 0.11 | 11 / 123 | 0 |
| 60 × 10 | 60 | 57 | 0 | 38 | 54 de 57 | 25.9 / 46.7 | 0.41 | 905 / 8003 | 0 |
| 120 × 20 | 60 | 21 | 0 | 40 | 14 de 21 | 67.9 / 139.3 | 1.52 | 6649 / 10006 | 0 |
| 240 × 40 | 60 | 1 | 0 | 39 | 1 de 1 | 192.2 / 343.5 | 5.58 | 9864 / 10151 | 0 |

### Por holgura de capacidad

| Holgura | Inst. | BCDP sin plan | BFD sin plan | BCDP = óptimo / óptimos |
|---|---|---|---|---|
| 1,0 | 120 | 7 | 117 | 78 / 86 |
| 1,2 | 120 | 0 | 99 | 78 / 87 |
| 1,5 | 120 | 0 | 10 | 79 / 86 |

## 2. Instancias tipo VNRT (clúster G5 y catálogo de la web, CPU completa)

- Instancias: 60. CP-SAT: 38 con óptimo certificado, 0 solo factibles, 22 infactibles, 0 sin resolver en el límite.

| Métrica | BCDP v2 | BFD (HLD) |
|---|---|---|
| Sin plan en instancias factibles (38) | 1 (2.6 %) | 0 (0.0 %) |
| Igual al óptimo (sobre las 38 con óptimo) | 36 (94.7 %) | 38 (100.0 %) |
| Servidores de más frente al óptimo: promedio / peor caso (cuando hay plan) | 0.03 / 1 | 0.00 / 0 |
| Garantía: servidores de más como máximo (Z − cota inferior de CP-SAT): 0 / 1 / 2 o más | 36 / 1 / 0 | 38 / 0 / 0 |
| Con plan en ambos (37): BCDP mejor / igual / peor que BFD | 0 / 36 / 1 | |

## 3. Escalabilidad (solo heurísticas; generador con holgura 1,2 y 25 % de servidores ocupados)

| VMs × servidores | BCDP ms sin límite (media / máx) | BCDP con límite de 1 s | BFD ms (media) | Z BCDP / BFD (media) |
|---|---|---|---|---|
| 500 × 80 | 570 / 591 | plan | 22 | 38.7 / — |
| 1000 × 160 | 2041 / 2189 | timeout | 91 | 78.0 / — |
| 2000 × 320 | 7754 / 8600 | timeout | 345 | 154.0 / — |

Con el límite de 1 s el servicio responde `PLANNING_TIMEOUT` y el slice se rechaza con ese motivo (no queda esperando).

Equipo de la medición: 2 núcleos; Python 3.13.18; OR-Tools CP-SAT.

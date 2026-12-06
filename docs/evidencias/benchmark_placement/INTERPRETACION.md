# Cómo leer el benchmark del VM Placement (para la defensa de R4-D)

Fuente de las cifras: [RESUMEN.md](RESUMEN.md), generado por `tools/benchmark_placement/benchmark.py` sobre el mismo
código que corre en el servicio `vm-placement` (revisión a9a1d92, desplegada en el app server). Reproducible con
`pip install ortools` y `python tools/benchmark_placement/benchmark.py` (unos 30 min con 2 núcleos).

## Qué se comparó

- **Función objetivo (R4-D-02):** minimizar Z = servidores vacíos que el slice empieza a usar, sujeto a que en cada
  servidor y en cada dimensión (vCPU con sobreasignación 2:1, CPU real ≤ 85 %, RAM, disco) lo usado más lo nuevo no
  supere la capacidad. Las tres variantes resuelven exactamente ese problema.
- **BCDP v2** (heurística del orquestador), **BFD** del HLD y **CP-SAT** (solver exacto, solo como referencia).
- **360 instancias del generador original de bcdp2.py** (6 → 240 VMs, 3 → 40 servidores; holguras 1,0 / 1,2 / 1,5; con y
  sin servidores ya ocupados). Todas son factibles por construcción.
- **60 instancias «VNRT»**: 3–6 servidores como los del clúster (4 núcleos, 3,9 GB, 9 GB), la mitad con VMs previas, y
  slices de 3–10 VMs del catálogo de la web con CPU al 100 % por vCPU (el supuesto del orquestador).

## Mensajes para la exposición

1. **BCDP v2 casi no rechaza slices que sí caben:** 7 de 360 (1,9 %), frente a 226 de 360 (62,8 %) de BFD. Los 7
   rechazos ocurren solo en instancias sin margen (holgura 1,0) de 6–24 VMs.
2. **Calidad:** donde CP-SAT certifica el óptimo (259 instancias), BCDP v2 lo alcanza en 235 (90,7 %) y, cuando no, usa
   como máximo **1 servidor de más** (promedio +0,07). BFD alcanza el óptimo en 27 (10,4 %) y llega a usar 7 de más.
3. **Nunca peor que BFD en el generador:** con plan en ambos (134 instancias), BCDP es mejor en 102 e igual en 32.
4. **Tiempo acotado (R4-D-06):** 192 ms de media y 344 ms como máximo con 240 VMs; ninguna de las 420 instancias superó
   el límite de 1 s del servicio. Con 500 VMs tarda ~0,6 s; con 1000 o más VMs el servicio corta a 1 s y responde
   `PLANNING_TIMEOUT` (el slice se rechaza con ese motivo, no se queda esperando).
5. **¿Por qué no el solver?** CP-SAT no logró certificar el óptimo en 10 s para 39 de 60 instancias de 120 VMs ni para 59
   de 60 de 240 VMs; su tiempo crece sin control y la regla del curso pide solo solver o solo heurística.

## Lo que hay que decir con honestidad (por si preguntan)

- **Las cifras no son las del LAB7.** El LAB7 citaba «1/360 sin plan, +0,05 servidores, 95 % óptimo, BFD 170/360»
  apoyándose en un archivo que no está en el repositorio. Esta medición, reproducible, da 7/360, +0,07, 90,7 % y BFD
  226/360: la misma conclusión con números algo menos favorables. Usar estos.
- **En el tamaño del clúster actual, BFD rinde igual o mejor.** En las 38 instancias VNRT factibles, BFD acertó el
  óptimo en las 38; BCDP v2 en 36: en `vnrt-17` rechazó un slice que cabía y en `vnrt-41` abrió un servidor de más.
  Causa: el paso de *refinamiento* de BCDP cambia una VM grande por dos chicas para llenar mejor un servidor; la grande
  luego no cabe por CPU real en los demás ocupados. La ventaja de BCDP aparece cuando el problema crece o se ajusta
  (puntos 1–3), que es lo que pide el curso: escalar más allá del clúster actual.
- **Mejora aplicada después (PR #3, doble pasada):** ejecutar el núcleo de BCDP con y sin refinamiento y quedarse con
  el menor Z resuelve las 2 instancias VNRT (38/38 óptimas) y recupera 1 de los 7 rechazos del generador (6/360), a
  cambio de más tiempo (283 ms de media con 240 VMs). Sigue siendo una heurística pura. Las cifras de arriba son de
  la versión de una pasada; las de la doble pasada están en [DOBLE_PASADA.md](DOBLE_PASADA.md).
- **CP-SAT recibió el plan de BCDP como punto de partida** y una cota inferior volumétrica válida; eso solo sirve para
  certificar óptimos, no cambia cuál es el óptimo. Sus tiempos son de referencia, no una comparación justa de velocidad.
- Medido en un equipo de 2 núcleos; el app server puede ser más lento o más rápido.

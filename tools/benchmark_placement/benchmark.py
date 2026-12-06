"""Comparación del VM Placement: BCDP v2 (el que usa el orquestador) frente a BFD (HLD) y al óptimo de CP-SAT.

Reproduce la evaluación citada en el LAB7 (360 instancias de 6 a 240 VMs y 3 a 40 servidores) con el MISMO código
que corre en el servicio vm-placement (`g5_placement.engine`, sin cambios), y añade:
  - 60 instancias «VNRT»: servidores como los del clúster G5 (4 núcleos, ~3,9 GB, 9 GB de disco), VMs del catálogo
    de tamaños de la web y demanda de CPU completa (100 % por vCPU, el supuesto del orquestador sin perfil);
  - una serie de escalabilidad (500–2000 VMs) solo con las heurísticas, con y sin el límite de 1 s del servicio.

Uso (desde la raíz del repo; requiere `pip install ortools`):
    python tools/benchmark_placement/benchmark.py            # todo; reanuda si ya hay resultados
    python tools/benchmark_placement/benchmark.py --resumen  # solo recalcula el resumen desde el CSV
Salidas en docs/evidencias/benchmark_placement/: resultados.csv, escalabilidad.csv y RESUMEN.md.
"""
import argparse
import csv
import math
import os
import random
import statistics
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "services" / "vm-placement" / "src"))
from g5_placement import engine  # noqa: E402  (mismo módulo que el servicio)

SALIDA = RAIZ / "docs" / "evidencias" / "benchmark_placement"
DIMS = engine.DIMS

# ---------------------------------------------------------------- instancias

TAMANOS = [(6, 3), (12, 4), (24, 6), (60, 10), (120, 20), (240, 40)]
HOLGURAS = [1.0, 1.2, 1.5]
SEMILLAS = range(10)


def generar_datos(N, M, semilla=10, ocupados=0, holgura=1.0):
    """Generador original de bcdp2.py (idéntico a tests/app/test_placement.py).

    Reparte las VMs en M grupos al azar y dimensiona cada servidor para su grupo con un factor `holgura`; por
    construcción toda instancia es factible (ese reparto cabe). Con holgura 1,0 el reparto plantado no deja margen.
    """
    rng = random.Random(semilla)
    cpu = [rng.randint(1, 4) for _ in range(N)]
    ram = [rng.choice([1, 2, 4, 8]) for _ in range(N)]
    disco = [rng.choice([4, 8, 16, 32]) for _ in range(N)]
    demanda = [cpu[i] * rng.randint(20, 70) for i in range(N)]
    a = [int(h < ocupados) for h in range(M)]
    cpu_previa = [2 * v for v in a]; ram_previa = [2 * v for v in a]; disco_previo = [8 * v for v in a]
    fondo = [25 + 25 * v for v in a]
    orden = list(range(N)); rng.shuffle(orden)
    grupos = [orden[h::M] for h in range(M)]
    cap = []
    for h, g in enumerate(grupos):
        c_nom = 1 + math.ceil(holgura * (cpu_previa[h] + sum(cpu[i] for i in g)) / 2)
        c_real = math.ceil(holgura * (fondo[h] + sum(demanda[i] for i in g)) / 85)
        f = max(2, c_nom, c_real)
        cap.append([2 * (f - 1), 85 * f, ram_previa[h] + math.ceil(holgura * 1.10 * sum(ram[i] for i in g)),
                    disco_previo[h] + math.ceil(holgura * 1.10 * sum(disco[i] for i in g))])
    uso = [[cpu_previa[h], fondo[h], ram_previa[h], disco_previo[h]] for h in range(M)]
    dem = [[cpu[i], demanda[i], ram[i], disco[i]] for i in range(N)]
    return {"N": N, "M": M, "a": a, "_cap": cap, "_uso": uso, "_dem": dem}


# Tamaños de VM de la web (vCPU, RAM MB, disco MB): pequeña, estándar, mediana, grande, extra grande, ubuntu, alpine.
CATALOGO = [(1, 512, 1024), (1, 512, 4096), (1, 1024, 2048), (2, 1024, 2048), (2, 2048, 4096), (1, 1024, 4096),
            (1, 512, 1024)]


def generar_vnrt(semilla):
    """Clúster como el del G5: 3–6 servidores de 4 núcleos (vCPU 2:1 → 8, CPU real 85 % → 340), 3935 MB y 9 GB;
    la mitad ya con 1–2 VMs de otros slices; slice de 3–10 VMs del catálogo con CPU completa (100 por vCPU)."""
    rng = random.Random(1000 + semilla)
    M = rng.randint(3, 6)
    cap = [[8, 340, 3935, 9 * 1024] for _ in range(M)]
    uso, a = [], []
    for _ in range(M):
        if rng.random() < 0.5:
            v = [rng.choice(CATALOGO) for _ in range(rng.randint(1, 2))]
            vc = sum(x[0] for x in v)
            uso.append([vc, min(300, 100 * vc), 512 + sum(x[1] for x in v), sum(x[2] for x in v)])
            a.append(1)
        else:
            uso.append([0, 0, 512, 0]); a.append(0)
    N = rng.randint(3, 10)
    dem = []
    for _ in range(N):
        vc, ram, disco = rng.choice(CATALOGO)
        dem.append([vc, 100 * vc, ram, disco])
    return {"N": N, "M": M, "a": a, "_cap": cap, "_uso": uso, "_dem": dem}


def instancias():
    """(id, familia, holgura, ocupados, datos) de las 360 + 60 instancias, en orden fijo."""
    for N, M in TAMANOS:
        for holgura in HOLGURAS:
            for ocupados in (0, max(1, M // 4)):
                for s in SEMILLAS:
                    semilla = 100 * N + 10 * s + ocupados
                    yield ("g-%d-%d-%.1f-%d-%d" % (N, M, holgura, ocupados, s), "generador", holgura, ocupados,
                           generar_datos(N, M, semilla, ocupados, holgura))
    for s in range(60):
        yield ("vnrt-%02d" % s, "vnrt", "", "", generar_vnrt(s))


# ---------------------------------------------------------------- algoritmos

def correr_heuristica(nombre, d, limite_s=None, con_plan=False):
    f = engine.bcdp_v2 if nombre == "bcdp" else engine.bfd_hld
    t0 = time.perf_counter()
    try:
        asg = f(d, deadline=None if limite_s is None else time.monotonic() + limite_s)
        estado = "plan" if asg is not None else "sin_plan"
    except engine.Timeout:
        asg, estado = None, "timeout"
    ms = (time.perf_counter() - t0) * 1000
    z = None
    if asg is not None:
        ok, z = engine.validar(d, asg)
        estado = "plan" if ok else "invalido"
    return (estado, z, ms, asg) if con_plan else (estado, z, ms)


def limite_cpsat(N):
    return 3.0 if N <= 24 else 8.0 if N <= 60 else 10.0


def cota_volumetrica(d):
    """Cota inferior válida de Z: en cada dimensión, lo que no cabe en el espacio libre de los servidores ya
    ocupados debe ir a servidores vacíos; se necesitan al menos k vacíos, con k mínimo tal que los k de mayor
    capacidad libre lo cubran. Se toma el máximo entre dimensiones."""
    M, cap, uso, dem, a = d["M"], d["_cap"], d["_uso"], d["_dem"], d["a"]
    cota = 0
    for q in range(DIMS):
        resto = sum(v[q] for v in dem) - sum(max(0, cap[h][q] - uso[h][q]) for h in range(M) if a[h])
        libres = sorted((cap[h][q] - uso[h][q] for h in range(M) if not a[h]), reverse=True)
        k = 0
        while resto > 0 and k < len(libres):
            resto -= libres[k]; k += 1
        cota = max(cota, k)
    return cota


def cpsat(d, limite_s, pista=None):
    """Óptimo de referencia: mismo modelo que el validador (4 dimensiones, uso previo) y misma función objetivo Z
    = servidores vacíos que pasan a usarse. `pista`: plan inicial (el de BCDP) para partir de una solución; no cambia
    el óptimo. Se añade la cota volumétrica (válida) para poder certificar. Devuelve (estado, Z, cota_inferior, ms)."""
    from ortools.sat.python import cp_model
    N, M = d["N"], d["M"]
    cap, uso, dem, a = d["_cap"], d["_uso"], d["_dem"], d["a"]
    m = cp_model.CpModel()
    x = [[m.NewBoolVar("") for _ in range(M)] for _ in range(N)]
    y = [m.NewBoolVar("") for _ in range(M)]
    for i in range(N):
        m.AddExactlyOne(x[i])
        for h in range(M):
            if any(uso[h][q] + dem[i][q] > cap[h][q] for q in range(DIMS)):
                m.Add(x[i][h] == 0)
            elif not a[h]:
                m.AddImplication(x[i][h], y[h])
    for h in range(M):
        for q in range(DIMS):
            m.Add(sum(dem[i][q] * x[i][h] for i in range(N)) <= cap[h][q] - uso[h][q])
        if a[h]:
            m.Add(y[h] == 0)
    z_var = sum(y[h] for h in range(M) if not a[h])
    m.Add(z_var >= cota_volumetrica(d))
    m.Minimize(z_var)
    if pista:
        for i in range(N):
            for h in range(M):
                m.AddHint(x[i][h], int(pista.get(i) == h))
        usados = set(pista.values())
        for h in range(M):
            m.AddHint(y[h], int(h in usados and not a[h]))
    s = cp_model.CpSolver()
    s.parameters.max_time_in_seconds = limite_s
    s.parameters.num_workers = max(1, min(8, os.cpu_count() or 1))
    s.parameters.random_seed = 0
    t0 = time.perf_counter()
    st = s.Solve(m)
    ms = (time.perf_counter() - t0) * 1000
    if st == cp_model.OPTIMAL:
        z = int(round(s.ObjectiveValue()))
        asg = {i: next(h for h in range(M) if s.Value(x[i][h])) for i in range(N)}
        ok, zv = engine.validar(d, asg)       # comprobación independiente del plan del solver
        assert ok and zv == z, "plan del solver inválido"
        return "optimo", z, z, ms
    if st == cp_model.FEASIBLE:
        return "factible", int(round(s.ObjectiveValue())), int(math.ceil(s.BestObjectiveBound() - 1e-9)), ms
    if st == cp_model.INFEASIBLE:
        return "infactible", None, None, ms
    return "desconocido", None, int(math.ceil(s.BestObjectiveBound() - 1e-9)), ms


# ---------------------------------------------------------------- ejecución

CAMPOS = ["id", "familia", "N", "M", "holgura", "ocupados",
          "bcdp_estado", "bcdp_z", "bcdp_ms", "bcdp1s_estado", "bfd_estado", "bfd_z", "bfd_ms",
          "cpsat_estado", "cpsat_z", "cpsat_cota", "cpsat_ms", "cpsat_limite_s"]


def ejecutar():
    SALIDA.mkdir(parents=True, exist_ok=True)
    ruta = SALIDA / "resultados.csv"
    hechos = set()
    if ruta.exists():
        with open(ruta, newline="", encoding="utf-8") as f:
            hechos = {r["id"] for r in csv.DictReader(f)}
    nuevo = not ruta.exists()
    with open(ruta, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        for iid, fam, holg, ocup, d in instancias():
            if iid in hechos:
                continue
            b_est, b_z, b_ms, b_asg = correr_heuristica("bcdp", d, con_plan=True)
            b1_est, _, _ = correr_heuristica("bcdp", d, limite_s=1.0)
            f_est, f_z, f_ms = correr_heuristica("bfd", d)
            lim = limite_cpsat(d["N"])
            c_est, c_z, c_cota, c_ms = cpsat(d, lim, pista=b_asg if b_est == "plan" else None)
            w.writerow({"id": iid, "familia": fam, "N": d["N"], "M": d["M"], "holgura": holg, "ocupados": ocup,
                        "bcdp_estado": b_est, "bcdp_z": b_z, "bcdp_ms": round(b_ms, 2), "bcdp1s_estado": b1_est,
                        "bfd_estado": f_est, "bfd_z": f_z, "bfd_ms": round(f_ms, 2),
                        "cpsat_estado": c_est, "cpsat_z": c_z, "cpsat_cota": c_cota, "cpsat_ms": round(c_ms, 1),
                        "cpsat_limite_s": lim})
            f.flush()
            print(iid, b_est, b_z, f_est, f_z, c_est, c_z, "%.0f ms" % c_ms, flush=True)


def escalabilidad():
    ruta = SALIDA / "escalabilidad.csv"
    if ruta.exists():
        return
    filas = []
    for N, M in [(500, 80), (1000, 160), (2000, 320)]:
        for s in range(3):
            d = generar_datos(N, M, 7000 + s, M // 4, 1.2)
            b_est, b_z, b_ms = correr_heuristica("bcdp", d)
            b1_est, b1_z, b1_ms = correr_heuristica("bcdp", d, limite_s=1.0)
            f_est, f_z, f_ms = correr_heuristica("bfd", d)
            filas.append({"N": N, "M": M, "semilla": s, "bcdp_estado": b_est, "bcdp_z": b_z, "bcdp_ms": round(b_ms, 1),
                          "bcdp1s_estado": b1_est, "bcdp1s_ms": round(b1_ms, 1),
                          "bfd_estado": f_est, "bfd_z": f_z, "bfd_ms": round(f_ms, 1)})
            print("escala", filas[-1], flush=True)
    with open(ruta, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(filas[0]))
        w.writeheader(); w.writerows(filas)


# ---------------------------------------------------------------- resumen

def _n(x):
    return None if x in ("", None) else float(x)


def _pct(a, b):
    return "%.1f %%" % (100 * a / b) if b else "—"


def _fmt(x, d=1):
    return ("%." + str(d) + "f") % x if x is not None else "—"


def resumen():
    with open(SALIDA / "resultados.csv", newline="", encoding="utf-8") as f:
        filas = list(csv.DictReader(f))
    out = ["# Benchmark del VM Placement: BCDP v2 frente a BFD y al óptimo (CP-SAT)", "",
           "Generado por `tools/benchmark_placement/benchmark.py` con el código del servicio `vm-placement` "
           "(`g5_placement.engine`, sin cambios). Z = servidores vacíos que el slice empieza a usar (función objetivo).",
           "Cada plan heurístico se comprobó con `engine.validar`; cada óptimo de CP-SAT también.", ""]

    def bloque(titulo, fs):
        n = len(fs)
        opt = [r for r in fs if r["cpsat_estado"] == "optimo"]
        fact = [r for r in fs if r["cpsat_estado"] in ("optimo", "factible")]
        out.append("## " + titulo)
        out.append("")
        out.append("- Instancias: %d. CP-SAT: %d con óptimo certificado, %d solo factibles, %d infactibles, %d sin "
                   "resolver en el límite." % (n, len(opt), len(fact) - len(opt),
                                               sum(r["cpsat_estado"] == "infactible" for r in fs),
                                               sum(r["cpsat_estado"] == "desconocido" for r in fs)))
        out.append("")
        out.append("| Métrica | BCDP v2 | BFD (HLD) |")
        out.append("|---|---|---|")
        sinplan = {a: sum(r[a + "_estado"] != "plan" for r in fact) for a in ("bcdp", "bfd")}
        out.append("| Sin plan en instancias factibles (%d) | %d (%s) | %d (%s) |" % (
            len(fact), sinplan["bcdp"], _pct(sinplan["bcdp"], len(fact)), sinplan["bfd"], _pct(sinplan["bfd"], len(fact))))
        conopt = {a: [r for r in opt if r[a + "_estado"] == "plan"] for a in ("bcdp", "bfd")}
        igual = {a: sum(_n(r[a + "_z"]) == _n(r["cpsat_z"]) for r in conopt[a]) for a in ("bcdp", "bfd")}
        gap = {a: (statistics.mean(_n(r[a + "_z"]) - _n(r["cpsat_z"]) for r in conopt[a]) if conopt[a] else None)
               for a in ("bcdp", "bfd")}
        peor = {a: (max(_n(r[a + "_z"]) - _n(r["cpsat_z"]) for r in conopt[a]) if conopt[a] else None)
                for a in ("bcdp", "bfd")}
        out.append("| Igual al óptimo (sobre las %d con óptimo) | %d (%s) | %d (%s) |" % (
            len(opt), igual["bcdp"], _pct(igual["bcdp"], len(opt)), igual["bfd"], _pct(igual["bfd"], len(opt))))
        out.append("| Servidores de más frente al óptimo: promedio / peor caso (cuando hay plan) | %s / %s | %s / %s |" % (
            _fmt(gap["bcdp"], 2), _fmt(peor["bcdp"], 0), _fmt(gap["bfd"], 2), _fmt(peor["bfd"], 0)))
        conc = {a: [r for r in fs if r[a + "_estado"] == "plan" and r["cpsat_cota"] not in ("", None)]
                for a in ("bcdp", "bfd")}
        dist = {a: [int(_n(r[a + "_z"]) - _n(r["cpsat_cota"])) for r in conc[a]] for a in ("bcdp", "bfd")}
        out.append("| Garantía: servidores de más como máximo (Z − cota inferior de CP-SAT): 0 / 1 / 2 o más | %s | %s |" % tuple(
            "%d / %d / %d" % (sum(x == 0 for x in dist[a]), sum(x == 1 for x in dist[a]), sum(x >= 2 for x in dist[a]))
            for a in ("bcdp", "bfd")))
        cmp_ = [r for r in fs if r["bcdp_estado"] == "plan" and r["bfd_estado"] == "plan"]
        mejor = sum(_n(r["bcdp_z"]) < _n(r["bfd_z"]) for r in cmp_)
        peor_bf = sum(_n(r["bcdp_z"]) > _n(r["bfd_z"]) for r in cmp_)
        out.append("| Con plan en ambos (%d): BCDP mejor / igual / peor que BFD | %d / %d / %d | |" % (
            len(cmp_), mejor, len(cmp_) - mejor - peor_bf, peor_bf))
        if any(r["holgura"] == "1.0" for r in fs):
            out.append("| Sin plan en factibles sin margen (holgura 1,0) | %s | %s |" % tuple(
                "%d de %d" % (sum(r[a + "_estado"] != "plan" for r in fact if r["holgura"] == "1.0"),
                              sum(1 for r in fact if r["holgura"] == "1.0")) for a in ("bcdp", "bfd")))
        out.append("")

    gen = [r for r in filas if r["familia"] == "generador"]
    vn = [r for r in filas if r["familia"] == "vnrt"]
    if gen:
        bloque("1. Instancias del generador de bcdp2.py (6–240 VMs, 3–40 servidores)", gen)
        out.append("### Por tamaño (tiempos en ms; CP-SAT con %s)" % "límite de 3 s hasta 24 VMs, 8 s hasta 60 y 10 s más")
        out.append("")
        out.append("| VMs × servidores | Inst. | Óptimos | BCDP sin plan | BFD sin plan | BCDP = óptimo | BCDP ms (media / máx) | BFD ms (media) | CP-SAT ms (media / máx) | BCDP con límite 1 s: timeouts |")
        out.append("|---|---|---|---|---|---|---|---|---|---|")
        for N, M in TAMANOS:
            fs = [r for r in gen if int(r["N"]) == N]
            if not fs:
                continue
            opt = [r for r in fs if r["cpsat_estado"] == "optimo"]
            bms = [_n(r["bcdp_ms"]) for r in fs]
            cms = [_n(r["cpsat_ms"]) for r in fs]
            out.append("| %d × %d | %d | %d | %d | %d | %d de %d | %s / %s | %s | %s / %s | %d |" % (
                N, M, len(fs), len(opt), sum(r["bcdp_estado"] != "plan" for r in fs),
                sum(r["bfd_estado"] != "plan" for r in fs),
                sum(r["bcdp_estado"] == "plan" and _n(r["bcdp_z"]) == _n(r["cpsat_z"]) for r in opt), len(opt),
                _fmt(statistics.mean(bms)), _fmt(max(bms)), _fmt(statistics.mean(_n(r["bfd_ms"]) for r in fs), 2),
                _fmt(statistics.mean(cms), 0), _fmt(max(cms), 0), sum(r["bcdp1s_estado"] == "timeout" for r in fs)))
        out.append("")
        out.append("### Por holgura de capacidad")
        out.append("")
        out.append("| Holgura | Inst. | BCDP sin plan | BFD sin plan | BCDP = óptimo / óptimos |")
        out.append("|---|---|---|---|---|")
        for h in ("1.0", "1.2", "1.5"):
            fs = [r for r in gen if r["holgura"] == h]
            opt = [r for r in fs if r["cpsat_estado"] == "optimo"]
            out.append("| %s | %d | %d | %d | %d / %d |" % (
                h.replace(".", ","), len(fs), sum(r["bcdp_estado"] != "plan" for r in fs),
                sum(r["bfd_estado"] != "plan" for r in fs),
                sum(r["bcdp_estado"] == "plan" and _n(r["bcdp_z"]) == _n(r["cpsat_z"]) for r in opt), len(opt)))
        out.append("")
    if vn:
        bloque("2. Instancias tipo VNRT (clúster G5 y catálogo de la web, CPU completa)", vn)
    ruta_e = SALIDA / "escalabilidad.csv"
    if ruta_e.exists():
        with open(ruta_e, newline="", encoding="utf-8") as f:
            es = list(csv.DictReader(f))
        out.append("## 3. Escalabilidad (solo heurísticas; generador con holgura 1,2 y 25 % de servidores ocupados)")
        out.append("")
        out.append("| VMs × servidores | BCDP ms sin límite (media / máx) | BCDP con límite de 1 s | BFD ms (media) | Z BCDP / BFD (media) |")
        out.append("|---|---|---|---|---|")
        for N in sorted({int(r["N"]) for r in es}):
            fs = [r for r in es if int(r["N"]) == N]
            bms = [_n(r["bcdp_ms"]) for r in fs]
            zb = [_n(r["bcdp_z"]) for r in fs if r["bcdp_z"]]
            zf = [_n(r["bfd_z"]) for r in fs if r["bfd_z"]]
            out.append("| %d × %s | %s / %s | %s | %s | %s / %s |" % (
                N, fs[0]["M"], _fmt(statistics.mean(bms), 0), _fmt(max(bms), 0),
                ", ".join(sorted({r["bcdp1s_estado"] for r in fs})), _fmt(statistics.mean(_n(r["bfd_ms"]) for r in fs), 0),
                _fmt(statistics.mean(zb)) if zb else "—", _fmt(statistics.mean(zf)) if zf else "—"))
        out.append("")
        out.append("Con el límite de 1 s el servicio responde `PLANNING_TIMEOUT` y el slice se rechaza con ese motivo "
                   "(no queda esperando).")
        out.append("")
    out.append("Equipo de la medición: %d núcleos; Python %s; OR-Tools CP-SAT." % (os.cpu_count() or 1, sys.version.split()[0]))
    (SALIDA / "RESUMEN.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--resumen", action="store_true", help="solo recalcular RESUMEN.md desde los CSV")
    args = p.parse_args()
    if not args.resumen:
        ejecutar()
        escalabilidad()
    resumen()

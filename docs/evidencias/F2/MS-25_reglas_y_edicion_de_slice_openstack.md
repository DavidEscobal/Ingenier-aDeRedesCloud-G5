# MS-25 — Reglas por VM en OpenStack (R5-I-03) y edición de un slice desplegado (R1B-I-13)

- **Fecha:** 28/11/2026. Ejecutó el usuario desde la web (`http://127.0.0.1:18080`); pings en la consola de cada VM.
- **Despliegue:** g5-app con la rama `os-red-por-enlace` (8f0f8dd, web corregida en 18c4e51).
- **Slice:** `reglas-bloqueo` (18cc8762…), plantilla `templates/os-reglas-bloqueo.topology.json`, modelo `per_link`.
- **Resultados de ping:** informados por el usuario. Eventos y plan: base del platform-manager (solo lectura).

## 1. Topología y reglas iniciales

| VM | Servidor | NICs (IP puesta a mano) | Regla de entrada inicial |
|---|---|---|---|
| a | worker1 | `lab` 10.100.10.1/24 | ICMP desde 10.100.10.0/24 |
| b | worker2 | `lab` 10.100.10.2/24 | **solo TCP 22** desde 10.100.10.0/24 |

Salida: todo IPv4 en ambas. Cada VM tiene su security group `rules-<vm>` con exactamente esas reglas (las de salida
por defecto de Neutron se reemplazan).

## 2. R5-I-03: las reglas bloquean y permiten

| Prueba | Esperado | Resultado |
|---|---|---|
| ping b → a | permitido (a acepta ICMP) | ✅ responde |
| ping a → b | bloqueado (b solo acepta SSH) | ✅ sin respuesta |
| Edición: agregar a b «ICMP desde 10.100.10.0/24» | ping a → b permitido | ✅ responde |

Las respuestas de un ping permitido vuelven sin regla de salida extra porque el security group es *stateful*.

## 3. R1B-I-13: edición del slice desplegado

| Hora (UTC) | Edición | Eventos principales |
|---|---|---|
| 05:44 | Agregar VM `c` (worker1, la ubicó el VM Placement) conectada a `a` por el enlace nuevo `link2` | `OS_CREATED network link2`, `port a.link2`, `server c`; **`OS_NIC_ATTACHED a`** (NIC en caliente); `OS_SCOPE lab: worker1+worker2; link2: worker1` |
| 20:29–20:43 | Cambios de reglas de `b` y `c` (ICMP) | Sin recrear VMs: `OS_PARALLEL 3 VMs en 1,1–1,6 s` (solo verificación), `READY` en ~8 s |

Configuración dentro de las VMs tras la edición: `a` eth1 = 10.100.20.1/24, `c` = 10.100.20.2/24.

| Prueba | Resultado |
|---|---|
| ping a → c con `c` sin reglas de entrada | ❌ esperado: una VM nueva bloquea todo lo entrante |
| ping a → c tras agregar a `c` «ICMP desde 10.100.20.0/24» | ✅ responde |
| ping a → b tras agregar a `b` ICMP | ✅ responde |

Plan final guardado: a (lab, link2; ICMP 10.100.10.0/24), b (lab; TCP 22 + ICMP 10.100.10.0/24),
c (link2; ICMP 10.100.20.0/24).

## 4. Qué demuestra

- **Edición sin recrear:** las VMs `a` y `b` siguieron corriendo (mismas consolas e IPs puestas a mano); solo se
  crearon los recursos nuevos y la NIC nueva se conectó a `a` en caliente.
- **Límite de broadcasts recalculado:** el enlace nuevo `link2`, con sus dos VMs en worker1, no sale de worker1
  (`OS_SCOPE`).
- **Reglas por VM:** el cambio de reglas se aplica al security group de la VM sin tocar lo demás.

## 5. Hallazgo y corrección

Los dos primeros intentos de cambiar las reglas de `b` fueron rechazados (HTTP 422, regla con origen vacío) y el aviso
quedaba arriba del panel, fuera de la vista; el usuario creyó que se había «desconfigurado». Corrección
(2c79d69, 18c4e51): el panel valida las reglas antes de enviar, muestra el rechazo junto a «Aplicar cambios», indica de
qué VM es cada cuadro de reglas y avisa cuando una VM nueva no acepta tráfico entrante.

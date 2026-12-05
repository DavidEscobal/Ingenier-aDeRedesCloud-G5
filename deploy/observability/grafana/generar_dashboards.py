"""Genera los dashboards de Grafana de G5. Uso: python generar_dashboards.py deploy/observability/grafana/dashboards"""
import json
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
DS = {"type": "prometheus", "uid": "g5-prometheus"}


class Board:
    def __init__(self):
        self.panels, self.y, self.x, self.row_h, self.id = [], 0, 0, 0, 1

    def add(self, kind, title, targets, w=12, h=8, unit=None, desc=None, **extra):
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        p = {"id": self.id, "type": kind, "title": title, "datasource": DS,
             "gridPos": {"x": self.x, "y": self.y, "w": w, "h": h},
             "targets": [dict({"datasource": DS, "refId": chr(65 + i)}, **t) for i, t in enumerate(targets)],
             "fieldConfig": {"defaults": {}, "overrides": []}, "options": {}}
        if unit:
            p["fieldConfig"]["defaults"]["unit"] = unit
        if desc:
            p["description"] = desc
        for k, v in extra.items():
            if k == "defaults":
                p["fieldConfig"]["defaults"].update(v)
            else:
                p[k] = v
        self.panels.append(p)
        self.id += 1
        self.x += w
        self.row_h = max(self.row_h, h)

    def row(self, title):
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append({"id": self.id, "type": "row", "title": title, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.id += 1
        self.y += 1

    def dump(self, uid, title, desc, name, refresh="30s", time_from="now-6h"):
        doc = {"uid": uid, "title": title, "description": desc, "tags": ["g5"], "schemaVersion": 39,
               "editable": False, "refresh": refresh, "time": {"from": time_from, "to": "now"},
               "timezone": "browser", "panels": self.panels, "templating": {"list": []}, "annotations": {"list": []}}
        (OUT / name).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def q(expr, legend=None, instant=False):
    t = {"expr": expr}
    if legend:
        t["legendFormat"] = legend
    if instant:
        t["instant"], t["range"] = True, False
    return t


THRESH = {"thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                                       {"color": "orange", "value": 0.7},
                                                       {"color": "red", "value": 0.85}]},
          "min": 0, "max": 1}
UPDOWN = {"mappings": [{"type": "value", "options": {"0": {"text": "CAÍDO", "color": "red"},
                                                     "1": {"text": "OK", "color": "green"}}}],
          "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}}

# --- 1. Capacidad (USE por servidor) -------------------------------------------------------------------------
b = Board()
b.row("Estado de los servidores")
b.add("stat", "Servidores disponibles", [q('g5_host_up', "{{host}}", True)], w=24, h=4, defaults=UPDOWN,
      options={"colorMode": "background", "graphMode": "none", "textMode": "value_and_name"},
      desc="g5_host_up: 1 si el agente Linux o Nova lo reportan sano.")
b.row("Utilización (método USE)")
b.add("bargauge", "CPU real (uso / núcleos)", [q('g5_host_cpu_real_ratio', "{{host}}", True)], w=8, unit="percentunit",
      defaults=THRESH, options={"orientation": "horizontal", "displayMode": "gradient"})
b.add("bargauge", "RAM comprometida por VMs", [q('g5_host_ram_committed_ratio', "{{host}}", True)], w=8,
      unit="percentunit", defaults=THRESH, options={"orientation": "horizontal", "displayMode": "gradient"})
b.add("bargauge", "Disco comprometido por VMs", [q('g5_host_disk_committed_ratio', "{{host}}", True)], w=8,
      unit="percentunit", defaults=THRESH, options={"orientation": "horizontal", "displayMode": "gradient"})
b.add("bargauge", "RAM real en uso (Linux)", [q('g5_host_memory_used_ratio', "{{host}}", True)], w=12,
      unit="percentunit", defaults=THRESH, options={"orientation": "horizontal", "displayMode": "gradient"},
      desc="Medida por el agente (MemAvailable). Sube con stress-ng --vm; la comprometida no cambia.")
b.add("bargauge", "Disco real en uso (Linux)", [q('g5_host_disk_used_ratio', "{{host}}", True)], w=12,
      unit="percentunit", defaults=THRESH, options={"orientation": "horizontal", "displayMode": "gradient"},
      desc="Sistema de archivos de los discos de VM. Sube con stress-ng --hdd (los qcow2 crecen al escribir).")
b.add("timeseries", "CPU real en el tiempo", [q('g5_host_cpu_real_ratio', "{{host}}")], unit="percentunit",
      defaults={"min": 0, "max": 1})
b.add("timeseries", "RAM comprometida en el tiempo", [q('g5_host_ram_committed_ratio', "{{host}}")],
      unit="percentunit", defaults={"min": 0, "max": 1})
b.add("timeseries", "VMs por servidor", [q('g5_host_vms', "{{host}}")], defaults={"min": 0, "decimals": 0})
b.add("timeseries", "vCPUs asignadas por servidor", [q('g5_host_vcpus_used', "{{host}}")],
      defaults={"min": 0, "decimals": 0})
b.row("App server (node-exporter)")
b.add("gauge", "Disco / del app server",
      [q('1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}', None, True)],
      w=6, unit="percentunit", defaults=THRESH)
b.add("gauge", "RAM del app server",
      [q('1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes', None, True)], w=6, unit="percentunit",
      defaults=THRESH)
b.add("timeseries", "CPU del app server", [q('1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m]))', "cpu")],
      unit="percentunit", defaults={"min": 0, "max": 1})
b.dump("g5-capacidad", "G5 Capacidad", "Método USE por servidor (Linux y OpenStack) y el propio app server.",
       "capacidad.json")

# --- 2. Plataforma (slices, jobs, placement, RED) ------------------------------------------------------------
b = Board()
b.row("Slices y despliegues")
b.add("stat", "Slices READY", [q('sum(g5_slices{status="READY"}) or vector(0)', None, True)], w=4, h=5)
b.add("stat", "Slices fallidos", [q('sum(g5_slices{status=~"FAILED.*"}) or vector(0)', None, True)], w=4, h=5,
      defaults={"thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                                             {"color": "red", "value": 1}]}})
b.add("stat", "Jobs activos", [q('g5_jobs_active', None, True)], w=4, h=5)
b.add("stat", "Job activo más antiguo", [q('g5_job_oldest_active_seconds', None, True)], w=4, h=5, unit="s",
      defaults={"thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                                             {"color": "orange", "value": 300},
                                                             {"color": "red", "value": 600}]}})
b.add("stat", "API OpenStack", [q('g5_openstack_api_ok', None, True)], w=4, h=5, defaults=UPDOWN,
      options={"colorMode": "background"})
b.add("stat", "Recolector de monitoreo", [q('g5_monitoring_collector_ok', None, True)], w=4, h=5, defaults=UPDOWN,
      options={"colorMode": "background"})
b.add("piechart", "Slices por proveedor y estado", [q('g5_slices', "{{provider}} {{status}}", True)], w=8)
b.add("timeseries", "Eventos de la plataforma (por 10 min)",
      [q('sum by (event) (increase(g5_platform_events_total[10m]))', "{{event}}")], w=16)
b.row("VM Placement")
b.add("timeseries", "Decisiones del placement (por 15 min)",
      [q('sum by (provider, status) (increase(g5_placement_decisions_total[15m]))', "{{provider}} {{status}}")],
      w=24)
b.row("Gateway (método RED)")
b.add("timeseries", "Peticiones por segundo por ruta",
      [q('sum by (route) (rate(g5_http_requests_total[5m]))', "{{route}}")], w=8, unit="reqps")
b.add("timeseries", "Errores (4xx / 5xx) por segundo",
      [q('sum by (status) (rate(g5_http_requests_total{status=~"[45].."}[5m]))', "{{status}}")], w=8, unit="reqps")
b.add("timeseries", "Latencia p95 por ruta",
      [q('histogram_quantile(0.95, sum by (le, route) (rate(g5_http_request_duration_seconds_bucket[5m])))',
         "{{route}}")], w=8, unit="s")
b.add("stat", "Servicios raspados", [q('up', "{{job}}", True)], w=24, h=4, defaults=UPDOWN,
      options={"colorMode": "background", "graphMode": "none", "textMode": "value_and_name"})
b.dump("g5-plataforma", "G5 Plataforma", "Slices, jobs, VM Placement y salud de los microservicios (RED).",
       "plataforma.json")

# --- 3. Seguridad (auditoría del IAM y alertas) --------------------------------------------------------------
b = Board()
b.row("Autenticación")
b.add("stat", "Logins fallidos (1 h)",
      [q('sum(increase(g5_iam_audit_events_total{action="login",outcome="denied"}[1h])) or vector(0)', None, True)],
      w=6, h=5, defaults={"decimals": 0, "thresholds": {"mode": "absolute", "steps": [
          {"color": "green", "value": None}, {"color": "orange", "value": 3}, {"color": "red", "value": 5}]}})
b.add("stat", "Bloqueos por rate limit (1 h)",
      [q('sum(increase(g5_iam_audit_events_total{action="login",outcome="rate_limited"}[1h])) or vector(0)',
         None, True)], w=6, h=5, defaults={"decimals": 0, "thresholds": {"mode": "absolute", "steps": [
          {"color": "green", "value": None}, {"color": "red", "value": 1}]}})
b.add("stat", "Operaciones denegadas (1 h)",
      [q('sum(increase(g5_iam_audit_events_total{action!~"login|session.expired|session.closed",outcome="denied"}[1h])) or vector(0)', None, True)],
      w=6, h=5, defaults={"decimals": 0})
b.add("stat", "Usuarios activos", [q('g5_iam_active_users', None, True)], w=6, h=5)
b.add("timeseries", "Logins por resultado (por 5 min)",
      [q('sum by (outcome) (increase(g5_iam_audit_events_total{action="login"}[5m]))', "{{outcome}}")], w=12)
b.add("timeseries", "Denegaciones por acción (por 10 min)",
      [q('sum by (action) (increase(g5_iam_audit_events_total{outcome="denied",action!~"login|session.expired|session.closed"}[10m]))',
         "{{action}}")], w=12)
b.row("API y alertas")
b.add("timeseries", "Tokens inválidos en el gateway (401 por 5 min)",
      [q('sum(increase(g5_http_requests_total{status="401"}[5m]))', "401")], w=12)
b.add("timeseries", "Alertas activas por categoría",
      [q('sum by (category, severity) (g5_alerts_firing)', "{{category}} {{severity}}")], w=12,
      defaults={"min": 0, "decimals": 0})
b.dump("g5-seguridad", "G5 Seguridad", "Auditoría del IAM (tipo CloudTrail) y alertas de seguridad.",
       "seguridad.json")
print("ok")

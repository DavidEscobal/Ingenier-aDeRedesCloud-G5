"""Exposición en formato de texto de Prometheus (0.0.4) a partir de la última muestra.

Servidores con el método USE (utilización de CPU real, vCPU, RAM y disco; salud) y la plataforma: slices por
estado, trabajos activos y totales de eventos del historial (contadores monótonos). Sin dependencias externas.
"""
from .normalize import hosts_from_sample


def _escape(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Exposition:
    def __init__(self):
        self.lines, self.declared = [], set()

    def add(self, name, kind, help_text, value, **labels):
        if value is None:
            return
        if name not in self.declared:
            self.declared.add(name)
            self.lines += ["# HELP %s %s" % (name, help_text), "# TYPE %s %s" % (name, kind)]
        label = ",".join('%s="%s"' % (k, _escape(v)) for k, v in sorted(labels.items()) if v is not None)
        self.lines.append("%s%s %s" % (name, "{%s}" % label if label else "", float(value)))

    def text(self):
        return "\n".join(self.lines) + "\n"


def _ratio(part, whole):
    return (part / whole) if part is not None and whole else None


def render(sample, now, collector_error, alerts_firing=None):
    out = Exposition()
    out.add("g5_monitoring_collector_ok", "gauge", "1 si la última recolección del platform-manager funcionó",
            0 if collector_error else 1)
    if sample is None:
        return out.text()
    out.add("g5_monitoring_sample_age_seconds", "gauge", "Antigüedad de la última muestra", now - sample["timestamp"])
    data = hosts_from_sample(sample, now)
    for h in data["linux"] + data["openstack"]:
        key = dict(host=h["id"], provider=h["provider"], zone=h.get("zone"))
        cores = h.get("cpu_cores") or 1
        out.add("g5_host_up", "gauge", "Servidor sano y con telemetría (1) o no (0)", 1 if h.get("healthy") else 0, **key)
        out.add("g5_host_cpu_cores", "gauge", "Núcleos de CPU del servidor", cores, **key)
        out.add("g5_host_cpu_real_ratio", "gauge", "CPU real usada / núcleos (USE: utilización)",
                _ratio(h.get("cpu_real_cent"), 100 * cores), **key)
        out.add("g5_host_vcpus_used", "gauge", "vCPU comprometidas por VMs", h.get("vcpus_used"), **key)
        out.add("g5_host_ram_committed_ratio", "gauge", "RAM comprometida por VMs / RAM del servidor",
                _ratio(h.get("ram_used_mb"), h.get("ram_mb")), **key)
        total, available = h.get("memory_total_mb"), h.get("memory_available_mb")
        if total and available is not None:
            out.add("g5_host_memory_used_ratio", "gauge", "RAM real en uso / total (medida por el agente)",
                    1 - available / total, **key)
        out.add("g5_host_disk_committed_ratio", "gauge", "Disco comprometido por VMs / disco del servidor",
                _ratio(h.get("disk_used_mb"), h.get("disk_mb")), **key)
        # Disco real (solo Linux: el agente mide el sistema de archivos donde viven los discos de las VMs). En
        # OpenStack no hay acceso a los workers; disk_available_least de Nova es un peor caso, no un uso real.
        disk_total, disk_free = h.get("disk_total_mb"), h.get("disk_free_mb")
        if h["provider"] == "linux" and disk_total and disk_free is not None:
            out.add("g5_host_disk_used_ratio", "gauge", "Disco real en uso / total (medido por el agente)",
                    1 - disk_free / disk_total, **key)
        out.add("g5_host_vms", "gauge", "VMs en el servidor", h.get("vms"), **key)
        if h.get("age_s") is not None:
            out.add("g5_host_telemetry_age_seconds", "gauge", "Antigüedad de la telemetría del servidor", h["age_s"], **key)
    out.add("g5_openstack_api_ok", "gauge", "1 si Nova respondió en la última muestra",
            0 if data.get("openstack_error") else 1)
    platform = sample.get("platform") or {}
    for row in platform.get("slices", []):
        out.add("g5_slices", "gauge", "Slices por proveedor y estado", row["n"],
                provider=row["provider"], status=row["status"])
    out.add("g5_jobs_active", "gauge", "Trabajos de despliegue o borrado en curso", platform.get("jobs_active"))
    out.add("g5_job_oldest_active_seconds", "gauge", "Antigüedad del trabajo activo más viejo",
            platform.get("oldest_active_job_s"))
    # FAILED y FAILED_CLEANED existen en 0 aunque nunca haya fallado un slice: la alerta SliceFallido usa increase(),
    # que no ve el salto de una serie que nace con su primer valor.
    events = {"FAILED": 0, "FAILED_CLEANED": 0, **(platform.get("events") or {})}
    for event, n in sorted(events.items()):
        out.add("g5_platform_events_total", "counter", "Eventos del historial de slices", n, event=event)
    for (severity, category), n in sorted((alerts_firing or {}).items()):
        out.add("g5_alerts_firing", "gauge", "Alertas activas recibidas de Alertmanager", n,
                severity=severity, category=category)
    return out.text()

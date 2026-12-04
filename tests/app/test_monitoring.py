"""D-13: Monitoring — normalización de la muestra del platform-manager, estado actual, historial y permisos."""
import asyncio
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from g5_monitoring import main
from g5_monitoring.normalize import hosts_from_sample

SERVICE = secrets.token_urlsafe(32)
HOOK = secrets.token_urlsafe(32)
USERS = {"tok-admin": {"active": True, "role": "admin"}, "tok-alumno": {"active": True, "role": "student"}}


def sample(ts, cpu=120):
    return {"timestamp": ts, "linux": [
        {"node": "server1", "zone": "linux", "enabled": True,
         "capacity": {"vcpus": 4, "memory_mb": 3840, "disk_gb": 6},
         "allocated": {"vms": 2, "vcpus": 2, "memory_mb": 1024, "disk_gb": 2},
         "metrics": {"timestamp": ts, "cpu_cores": 4, "cpu_real_cent": cpu, "memory_total_mb": 3936,
                     "memory_available_mb": 2500, "disk_free_mb": 9000, "disk_total_mb": 12000,
                     "load": [0.2, 0.1, 0.1],
                     "vms": [{"sid": "a" * 32, "vm": "vm1", "pid": 1, "rss_mb": 200, "cpu_cent": 7}]}},
        {"node": "server2", "zone": "linux", "enabled": True,
         "capacity": {"vcpus": 4, "memory_mb": 3840, "disk_gb": 6},
         "allocated": {"vms": 0, "vcpus": 0, "memory_mb": 0, "disk_gb": 0}, "error": "server2/metrics: timeout"},
        {"node": "server3", "zone": "linux", "enabled": False,
         "capacity": {"vcpus": 4, "memory_mb": 3840, "disk_gb": 6},
         "allocated": {"vms": 0, "vcpus": 0, "memory_mb": 0, "disk_gb": 0},
         "metrics": {"timestamp": ts, "cpu_cores": 4, "cpu_real_cent": 5, "vms": []}}],
        "openstack": {"hosts": [
            {"node": "worker1", "zone": "zona-a", "state": "up", "status": "enabled", "vcpus": 4, "vcpus_used": 2,
             "memory_mb": 3936, "memory_mb_used": 1536, "local_gb": 9, "local_gb_used": 2,
             "disk_available_least": 1, "running_vms": 2, "load": [0.8, 0.5, 0.3],
             "vm_usage": [{"sid": "abcd1234", "vm": "vm1", "pid": "srv-1", "cpu_cent": 80, "rss_mb": 410, "memory_mb": 512}]},
            {"node": "worker2", "zone": "nova", "state": "down", "status": "enabled", "vcpus": 4, "vcpus_used": 0,
             "memory_mb": 3936, "memory_mb_used": 512, "local_gb": 9, "local_gb_used": 0,
             "disk_available_least": None, "running_vms": 0}]}}


class Normalize(unittest.TestCase):
    def test_linux_y_openstack(self):
        now = time.time()
        data = hosts_from_sample(sample(now - 4), now)
        s1, s2, s3 = data["linux"]
        self.assertEqual((s1["cpu_cores"], s1["vcpus_max"], s1["vcpus_used"], s1["ram_used_mb"], s1["disk_mb"]),
                         (4, 4, 2, 1024, 6144))
        self.assertTrue(s1["healthy"] and s1["occupied"])
        self.assertAlmostEqual(s1["age_s"], 4, delta=0.5)
        self.assertFalse(s2["healthy"]); self.assertIsNone(s2["cpu_real_cent"]); self.assertIn("timeout", s2["error"])
        self.assertFalse(s3["healthy"]); self.assertEqual(s3["error"], "en mantenimiento")
        w1, w2 = data["openstack"]
        self.assertEqual(w1["zone"], "zona-a")
        self.assertEqual(w1["disk_used_mb"], 2 * 1024)       # manda lo comprometido en Nova (local_gb_used)
        self.assertEqual(w1["disk_free_mb"], 1024)           # disk_available_least solo se informa
        self.assertEqual(w1["cpu_real_cent"], 80)           # max(carga 0,8 → 80, VMs de G5 medidas 80)
        self.assertEqual((w1["load"], w1["vm_usage"][0]["cpu_cent"]), ([0.8, 0.5, 0.3], 80))   # Nova: VMs de G5
        self.assertFalse(w2["healthy"]); self.assertEqual(w2["vm_usage"], [])
        self.assertIsNone(w2["cpu_real_cent"])              # sin carga del compute: demanda completa en el placement

    def test_cpu_real_openstack_carga_del_host_y_vms_de_g5(self):
        from g5_monitoring.normalize import openstack_cpu_real
        vm = lambda cent: {"cpu_cent": cent}
        self.assertEqual(openstack_cpu_real([0.1, 0.1, 0.1], []), 10)                  # compute en reposo
        self.assertEqual(openstack_cpu_real([2.6, 1.0, 0.4], [vm(5)]), 260)            # VMs de otros grupos estresadas
        self.assertEqual(openstack_cpu_real([0.4, 0.2, 0.1], [vm(98), vm(97)]), 195)   # stress-ng recién iniciado en G5
        self.assertEqual(openstack_cpu_real([0.3, 0.2, 0.1], [vm(None)]), 30)          # primera muestra de la VM
        self.assertIsNone(openstack_cpu_real(None, [vm(98)]))                          # sin visión del host completo


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        (d / "svc").write_text(SERVICE + "\n", encoding="utf-8")
        (d / "plat").write_text(secrets.token_urlsafe(24), encoding="utf-8")
        (d / "hook").write_text(HOOK + "\n", encoding="utf-8")
        cls.env = {"MONITORING_TOKEN_FILE": str(d / "svc"), "PLATFORM_TOKEN_FILE": str(d / "plat"),
                   "ALERT_WEBHOOK_TOKEN_FILE": str(d / "hook"),
                   "MONITORING_DB_PATH": str(d / "m.db"), "MONITORING_INTERVAL_S": "0"}
        os.environ.update(cls.env)
        cls.ctx = TestClient(main.app)
        cls.client = cls.ctx.__enter__()

        def iam(request):
            user = USERS.get(request.headers.get("Authorization", "")[7:])
            return httpx.Response(200, json=user) if user else httpx.Response(401, json={})
        main.app.state.iam = httpx.AsyncClient(base_url="http://iam", transport=httpx.MockTransport(iam))

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)
        for k in cls.env:
            os.environ.pop(k, None)
        cls.tmp.cleanup()

    def get(self, path, token):
        return self.client.get(path, headers={"Authorization": "Bearer " + token})

    def test_estado_historial_y_permisos(self):
        self.assertEqual(self.client.get("/v1/monitoring/state").status_code, 401)
        self.assertEqual(self.get("/v1/monitoring/state", "otro").status_code, 401)
        now = time.time()
        for n, cpu in enumerate((100, 150, 200)):
            main.app.state.samples.add(sample(now - 30 + 10 * n, cpu))
        r = self.get("/v1/monitoring/state?provider=linux", SERVICE)
        self.assertEqual(r.status_code, 200, r.text)
        hosts = r.json()["hosts"]
        self.assertEqual([h["id"] for h in hosts], ["server1", "server2", "server3"])
        self.assertEqual(hosts[0]["cpu_real_cent"], 200)
        self.assertTrue(hosts[0]["vm_usage"])
        alumno = self.get("/v1/monitoring/state", "tok-alumno").json()["hosts"]
        self.assertEqual(len(alumno), 5)
        self.assertFalse(any(h["vm_usage"] for h in alumno))          # el detalle por VM es solo de admin
        self.assertTrue(self.get("/v1/monitoring/state", "tok-admin").json()["hosts"][0]["vm_usage"])
        h = self.get("/v1/monitoring/history?host=server1&minutes=5", "tok-alumno").json()
        self.assertEqual([p["cpu_real_cent"] for p in h["points"]], [100, 150, 200])
        self.assertEqual(self.get("/v1/monitoring/history?host=serverX", SERVICE).status_code, 404)

    def test_metricas_prometheus_y_alertas_de_alertmanager(self):
        now = time.time()
        s = sample(now - 5, 200)
        s["platform"] = {"slices": [{"provider": "linux", "status": "READY", "n": 2},
                                    {"provider": "openstack", "status": "FAILED_CLEANED", "n": 1}],
                         "jobs_active": 1, "oldest_active_job_s": 42.0,
                         "events": {"FAILED": 3, "RETRY": 7, "READY": 9}}
        main.app.state.samples.add(s)
        text = self.client.get("/metrics").text                    # sin token: solo red interna
        self.assertIn('g5_host_up{host="server1",provider="linux",zone="linux"} 1.0', text)
        self.assertIn('g5_host_up{host="server2",provider="linux",zone="linux"} 0.0', text)
        self.assertIn('g5_host_cpu_real_ratio{host="server1",provider="linux",zone="linux"} 0.5', text)
        self.assertIn('g5_slices{provider="openstack",status="FAILED_CLEANED"} 1.0', text)
        self.assertIn('g5_platform_events_total{event="FAILED"} 3.0', text)
        # Uso real (estrés): RAM 1 - 2500/3936 y disco 1 - 9000/12000, solo Linux (en OpenStack no se mide)
        self.assertIn('g5_host_memory_used_ratio{host="server1",provider="linux",zone="linux"} 0.3648', text)
        self.assertIn('g5_host_disk_used_ratio{host="server1",provider="linux",zone="linux"} 0.25', text)
        self.assertNotIn('g5_host_disk_used_ratio{host="worker1"', text)
        self.assertIn('g5_platform_events_total{event="FAILED_CLEANED"} 0.0', text)   # en 0, para increase()
        self.assertIn("# TYPE g5_platform_events_total counter", text)
        self.assertIn("g5_job_oldest_active_seconds 42.0", text)
        alert = {"status": "firing", "fingerprint": "abc", "startsAt": "2026-12-02T10:00:00Z",
                 "labels": {"alertname": "LoginFuerzaBruta", "severity": "critical", "category": "seguridad"},
                 "annotations": {"summary": "6 inicios de sesión fallidos en 5 min"}}
        hook = lambda token, body: self.client.post("/v1/alerts/webhook", json=body,
                                                    headers={"Authorization": "Bearer " + token})
        self.assertEqual(hook("otro", {"alerts": [alert]}).status_code, 401)
        self.assertEqual(hook(HOOK, {"x": 1}).status_code, 422)
        self.assertEqual(hook(HOOK, {"alerts": [alert]}).json(), {"received": 1})
        self.assertEqual(self.get("/v1/alerts", "tok-alumno").status_code, 403)   # solo el administrador
        active = self.get("/v1/alerts", "tok-admin").json()["alerts"]
        self.assertEqual([(a["alertname"], a["severity"], a["status"]) for a in active],
                         [("LoginFuerzaBruta", "critical", "firing")])
        self.assertIn('g5_alerts_firing{category="seguridad",severity="critical"} 1.0', self.client.get("/metrics").text)
        hook(HOOK, {"alerts": [dict(alert, status="resolved")]})
        self.assertEqual(self.get("/v1/alerts", "tok-admin").json()["alerts"], [])
        self.assertEqual(self.get("/v1/alerts?state=all", "tok-admin").json()["alerts"][0]["status"], "resolved")


class Collector(unittest.TestCase):
    def test_collect_once(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        seen = []

        def platform(request):
            seen.append(request.headers["Authorization"])
            return httpx.Response(200, json=sample(time.time()))
        state = SimpleNamespace(samples=main.Samples(Path(tmp.name) / "s.db", 3600), platform_token="p" * 20,
                                platform=httpx.AsyncClient(base_url="http://pm", transport=httpx.MockTransport(platform)))
        self.addCleanup(state.samples.close)
        self.assertTrue(asyncio.run(main.collect_once(SimpleNamespace(state=state))))
        self.assertEqual(seen, ["Bearer " + "p" * 20])
        self.assertEqual(state.samples.latest()["linux"][0]["node"], "server1")
        state.platform = httpx.AsyncClient(base_url="http://pm", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
        self.assertFalse(asyncio.run(main.collect_once(SimpleNamespace(state=state))))
        self.assertIn("503", state.last_error)
        old = main.Samples(Path(tmp.name) / "r.db", 60)
        old.add({"timestamp": time.time() - 3600}); old.add({"timestamp": time.time()})
        self.assertEqual(len(old.since(0)), 1)                     # retención
        old.close()


if __name__ == "__main__":
    unittest.main()

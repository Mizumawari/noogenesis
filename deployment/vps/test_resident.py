import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
spec=importlib.util.spec_from_file_location("resident",Path(__file__).with_name("resident.py"))
resident=importlib.util.module_from_spec(spec)
spec.loader.exec_module(resident)

class Probes(unittest.TestCase):
    def test_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg={"paths":[{"id":"collector","path":tmp+"/missing","max_age_seconds":30}],"min_free_bytes":0,"min_available_kib":0}
            events=list(resident.observations(cfg,Path(tmp)))
            self.assertTrue(any(e["type"]=="major_anomaly" and e["entity"]=="collector" for e in events))
            self.assertTrue(all(e["sensitivity"]=="internal" for e in events))
    def test_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"health"
            p.touch()
            cfg={"paths":[{"id":"collector","path":str(p),"max_age_seconds":30}],"min_free_bytes":0,"min_available_kib":0}
            self.assertTrue(any(e["type"]=="heartbeat" and e["entity"]=="collector" for e in resident.observations(cfg,Path(tmp))))
    def test_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg={"min_free_bytes":10**30,"min_available_kib":0}
            self.assertTrue(any(e["entity"]=="disk" and e["type"]=="major_anomaly" for e in resident.observations(cfg,Path(tmp))))
    def test_json_field_probe_catches_stale_last_success(self):
        import json, time
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"mdf_health.json"
            p.write_text(json.dumps({"ok":False,"last_success":"2026-01-01T00:00:00+00:00"}))
            cfg={"paths":[{"id":"mdf","path":str(p),"max_age_seconds":60,"field":"last_success"}],"min_free_bytes":0,"min_available_kib":0}
            self.assertTrue(any(e["entity"]=="mdf" and e["type"]=="major_anomaly" for e in resident.observations(cfg,Path(tmp))))
            p.write_text(json.dumps({"ok":True,"last_success":time.time()}))
            self.assertTrue(any(e["entity"]=="mdf" and e["type"]=="heartbeat" for e in resident.observations(cfg,Path(tmp))))

    def test_json_field_probe_huge_int_is_anomaly_not_crash(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"health.json"
            p.write_text('{"last_success": 1' + '0'*400 + '}')
            cfg={"paths":[{"id":"mdf","path":str(p),"max_age_seconds":60,"field":"last_success"}],"min_free_bytes":0,"min_available_kib":0}
            self.assertTrue(any(e["entity"]=="mdf" and e["type"]=="major_anomaly" for e in resident.observations(cfg,Path(tmp))))

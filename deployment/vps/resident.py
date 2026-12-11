"""Bounded live sessions using the existing Go runtime; no network or model calls."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import uuid

def event(kind, entity, evidence, magnitude=1):
    return dict(schema=1,id=uuid.uuid4().hex,source="vps-probe",observed_at=time.time(),
                type=kind,entity=entity,evidence_ref=evidence,magnitude=magnitude,
                confidence=1,sensitivity="internal",tags=["health"])

def observations(cfg, root):
    yield event("heartbeat","resident-host","local probe")
    free=shutil.disk_usage(root).free
    if free<cfg.get("min_free_bytes",10*2**30):
        yield event("major_anomaly","disk","free_bytes="+str(free))
    try:
        with open("/proc/meminfo") as f:
            mem=dict(line.split(":",1) for line in f)
        available=int(mem["MemAvailable"].split()[0])
        if available<cfg.get("min_available_kib",262144):
            yield event("major_anomaly","memory","available_kib="+str(available))
    except (OSError,KeyError,ValueError):
        yield event("major_anomaly","memory","probe unavailable")
    for probe in cfg.get("paths",[]):
        entity=probe["id"]
        try:
            age=time.time()-Path(probe["path"]).stat().st_mtime
            if 0<=age<=probe["max_age_seconds"]:
                yield event("heartbeat",entity,"fresh file mtime; not semantic verification")
                continue
        except OSError:
            pass
        yield event("major_anomaly",entity,"missing or stale probe file")

def run(args):
    root=args.state
    root.mkdir(parents=True,exist_ok=True)
    cfg=json.loads(args.probes.read_text())
    paths=cfg.get("paths",[])
    if not isinstance(paths,list) or len(paths)>32:
        raise ValueError("at most 32 local probes")
    ids=[p["id"] for p in paths]
    if len(set(ids))!=len(ids) or set(ids)&{"resident-host","disk","memory"}:
        raise ValueError("duplicate/reserved probe id")
    for p in paths:
        if not isinstance(p["id"],str) or not p["id"] or not Path(p["path"]).is_absolute() or not 1<=p["max_age_seconds"]<=86400:
            raise ValueError("invalid probe")
    # Stop rather than silently delete history. Operator must inspect/compact.
    if sum(p.stat().st_size for p in root.rglob("*") if p.is_file())>64*2**20:
        raise RuntimeError("resident state exceeds 64 MiB; inspect retention")
    if shutil.disk_usage(root).free<256*2**20:
        raise RuntimeError("insufficient disk reserve")
    command=[str(args.devrun),"-config",str(args.config),"-live","-tick","15",
             "-state",str(root/"generations"),"-resume","-keep","3",
             "-outbox",str(root/"escalations.jsonl"),"-outbox-limit","2000",
             "-checkpoint-every","1","-health",str(root/"health.next.json")]
    stopping=False
    def stop(*_):
        nonlocal stopping
        stopping=True
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    # Each session finishes cleanly, publishing final health and releasing
    # the existing runtime's lifetime outbox lock for consumers.
    with subprocess.Popen(command,stdin=subprocess.PIPE,text=True) as child:
        deadline=time.monotonic()+60
        try:
            while not stopping and time.monotonic()<deadline:
                if child.poll() is not None:
                    raise RuntimeError("runtime exited early")
                for ev in observations(cfg,root):
                    child.stdin.write(json.dumps(ev,allow_nan=False)+"\n")
                child.stdin.flush()
                until=min(deadline,time.monotonic()+15)
                while not stopping and time.monotonic()<until:
                    time.sleep(min(0.25,max(0,until-time.monotonic())))
            child.stdin.close()
            if child.wait(timeout=15)!=0:
                raise RuntimeError("runtime failed")
            health=root/"health.next.json"
            report=json.loads(health.read_text())
            os.replace(health,root/"health.json")
            if report.get("report",{}).get("outbox",{}).get("rejected",0) or report.get("report",{}).get("outbox",{}).get("conflicts",0):
                raise RuntimeError("outbox rejection/conflict; inspect health")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    return 0

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--devrun",type=Path,required=True)
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--probes",type=Path,required=True)
    p.add_argument("--state",type=Path,required=True)
    return run(p.parse_args())
if __name__=="__main__":
    sys.exit(main())

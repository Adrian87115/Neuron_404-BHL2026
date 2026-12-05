"""
End-to-end check of the bridge, using only the standard library.

    python smoke_test.py

It copies the bridge scripts into a temporary folder, starts a throwaway server
there, and sends real requests to it. Your own database and dropzone are never
touched. Run it with the virtual environment active.
"""

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
failures = []


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# Ignore any system proxy settings: we only ever talk to this machine.
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(base, method, path, body=None, headers=None):
    """Send a request and return (status code, decoded JSON or None, headers)."""
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base + path,
        data=body,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with opener.open(request, timeout=10) as response:
            status, raw, info = response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        status, raw, info = error.code, error.read(), error.headers
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    return status, data, info


def check(name, condition):
    print(("PASS  " if condition else "FAIL  ") + name)
    if not condition:
        failures.append(name)


def wait_until_up(base, server):
    for _ in range(100):
        if server.poll() is not None:
            return False
        try:
            call(base, "GET", "/api/state")
            return True
        except OSError:
            time.sleep(0.1)
    return False


def run_checks(base, dropzone):
    status, data, _ = call(base, "GET", "/api/state")
    check("empty state returns all channels as null",
          status == 200 and data["events"] is None and "server_time" in data)

    events = [
        {"id": "a", "discipline_tags": ["medics"], "freshness_pct": 80},
        {"id": "b", "discipline_tags": ["engineers"], "freshness_pct": 90},
        {"id": "c", "discipline_tags": ["medics"], "freshness_pct": 30},
    ]
    status, data, _ = call(base, "POST", "/api/ingest/events?sim_timestamp=10", events)
    check("POST ingest is accepted", status == 200 and data["file_synced"] is True)

    on_disk = json.loads((dropzone / "events.json").read_text(encoding="utf-8"))
    check("POST ingest also writes the dropzone file", on_disk == events)

    time.sleep(2.5)
    _, data, _ = call(base, "GET", "/api/history/events")
    check("the watcher does not record that write a second time", data["count"] == 1)

    status, data, _ = call(base, "GET", "/api/query/events?discipline=medics&min_freshness=50")
    check("event query filters by discipline and freshness",
          status == 200 and [e["id"] for e in data["events"]] == ["a"])

    (dropzone / "ai_stream.json").write_text('{"pipeline_stage": "BEGIN"}', encoding="utf-8")
    time.sleep(2.5)
    status, data, _ = call(base, "GET", "/api/state/ai_stream")
    check("a dropped file is picked up", status == 200 and data == {"pipeline_stage": "BEGIN"})

    (dropzone / "ai_stream.json").write_text('{"pipeline_stage": ', encoding="utf-8")
    time.sleep(2.5)
    _, data, _ = call(base, "GET", "/api/state/ai_stream")
    check("a broken file keeps the last good state", data == {"pipeline_stage": "BEGIN"})

    status, _, _ = call(base, "POST", "/api/ingest/events", b"not json")
    check("invalid JSON is rejected with 400", status == 400)

    status, _, _ = call(base, "POST", "/api/ingest/drones", {"wrong": "type"})
    check("wrong top-level type is rejected with 400", status == 400)

    status, _, _ = call(base, "GET", "/api/state/unknown")
    check("unknown channel returns 404", status == 404)

    status, _, _ = call(base, "GET", "/api/state/resources")
    check("channel without data returns 404", status == 404)

    call(base, "POST", "/api/ingest/events?sim_timestamp=20", events[:1])
    _, data, _ = call(base, "GET", "/api/history/events?from_ts=15&to_ts=25")
    check("history filters by time range",
          data["count"] == 1 and data["snapshots"][0]["sim_timestamp"] == 20)

    status, _, _ = call(base, "GET", "/api/history/events?limit=0")
    check("history rejects limit=0 with 422", status == 422)

    action = {"action_type": "RESCAN", "target_id": "drone-1", "payload": {"why": "test"}}
    status, record, _ = call(base, "POST", "/api/operator/action", action)
    check("operator action is created as PENDING",
          status == 201 and record["status"] == "PENDING")

    _, data, _ = call(base, "GET", "/api/operator/actions?status=PENDING")
    check("pending actions can be polled", data["count"] == 1)

    close = f"/api/operator/action/{record['id']}/status"
    status, data, _ = call(base, "POST", close, {"status": "DONE"})
    check("an action can be marked DONE", status == 200 and data["status"] == "DONE")

    status, _, _ = call(base, "POST", close, {"status": "FAILED"})
    check("a closed action cannot be closed again (409)", status == 409)

    status, _, _ = call(base, "POST", "/api/operator/action/9999/status", {"status": "DONE"})
    check("missing action returns 404", status == 404)

    _, data, _ = call(base, "GET", "/api/operator/actions?status=PENDING")
    check("the DONE action is no longer pending", data["count"] == 0)

    _, _, info = call(base, "GET", "/api/state", headers={"Origin": "http://example.local"})
    check("CORS allows any origin", info.get("access-control-allow-origin") == "*")


def run_clock_checks(base, dropzone):
    # Earlier checks posted events at simulation times 10 and then 20.
    _, data, _ = call(base, "GET", "/api/history/ai_stream")
    check("a dropped file takes the shared simulation time",
          data["snapshots"][0]["sim_timestamp"] == 10)

    (dropzone / "clock.json").write_text('{"sim_timestamp": 30}', encoding="utf-8")
    (dropzone / "drones.json").write_text("[]", encoding="utf-8")
    time.sleep(2.5)
    _, data, _ = call(base, "GET", "/api/history/drones")
    check("clock.json sets the time of dropped data",
          data["count"] == 1 and data["snapshots"][0]["sim_timestamp"] == 30)

    _, saved, _ = call(base, "POST", "/api/ingest/resources?sim_timestamp=5", {})
    _, state, _ = call(base, "GET", "/api/state")
    check("an older message keeps its time without rewinding the clock",
          saved["sim_timestamp"] == 5 and state["sim_time"] == 30)

    status, _, _ = call(base, "POST", "/api/clock", {"sim_timestamp": 40})
    on_disk = json.loads((dropzone / "clock.json").read_text(encoding="utf-8"))
    check("POST /api/clock sets and saves the clock",
          status == 200 and on_disk == {"sim_timestamp": 40})


def run_seeder_checks(base, work):
    seeder = [sys.executable, "seed_mock.py"]
    subprocess.run(seeder, cwd=work, check=True, timeout=30)
    time.sleep(2.5)
    _, data, _ = call(base, "GET", "/api/state")
    check("mock data reaches the API",
          len(data["events"]) == 6 and len(data["drones"]) == 4
          and data["ai_stream"] is not None and data["resources"] is not None)

    _, before, _ = call(base, "GET", "/api/history/drones?limit=500")
    subprocess.run(seeder + ["--simulate", "--ticks", "3", "--interval", "1.5"],
                   cwd=work, check=True, timeout=60)
    time.sleep(2.5)
    _, after, _ = call(base, "GET", "/api/history/drones?limit=500")
    check("simulation updates show up in history", after["count"] >= before["count"] + 3)

    _, state, _ = call(base, "GET", "/api/state")
    check("the simulator drives the simulation clock", state["sim_time"] == 64.5)


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        for name in ("main.py", "db.py", "seed_mock.py"):
            shutil.copy(SOURCE / name, work / name)

        port = free_port()
        base = f"http://127.0.0.1:{port}"
        server = subprocess.Popen([sys.executable, "main.py", "--port", str(port)], cwd=work)

        try:
            if not wait_until_up(base, server):
                print("FAIL  the server did not start (see the messages above)")
                return 1
            run_checks(base, work / "dropzone")
            run_clock_checks(base, work / "dropzone")
            run_seeder_checks(base, work)
        finally:
            server.terminate()
            server.wait(timeout=10)

    print()
    print(f"{len(failures)} check(s) failed" if failures else "All checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

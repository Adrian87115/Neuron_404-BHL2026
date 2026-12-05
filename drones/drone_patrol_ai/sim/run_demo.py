"""Run the onboard AI against the simulator and print a report.

    python -m sim.run_demo            # all scenarios, downlink written to ./out/
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drone_ai import DroneAI, OperatorCommand, SystemConfig  # noqa: E402
from drone_ai.telemetry import FileTransport  # noqa: E402
from drone_ai.vision import ChangeDetector  # noqa: E402
from sim.simulator import DroneSim, GroundTexture, SensorSuite, run  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out")


def pos_err(log):
    return np.hypot(*(log["truth"][:, :2] - log["est"][:, :2]).T)


def summarise(name, log, ai):
    e = pos_err(log)
    modes = []
    for m in log["mode"]:
        if not modes or modes[-1] != m:
            modes.append(m)
    print(f"\n== {name}")
    print(f"   position error: mean {e.mean():.2f} m, max {e.max():.2f} m, final {e[-1]:.2f} m"
          f"  (filter's own 1-sigma at end: {log['sigma'][-1]:.2f} m)")
    print(f"   images sent: {log['images']}, telemetry packets: {log['telemetry']}")
    print(f"   mode sequence: {' -> '.join(modes)}")
    if log["alerts"]:
        print(f"   alerts raised: {', '.join(sorted(log['alerts']))}")
    return e


def scenario_patrol_with_detection():
    objects = [(40.0, 20.0), (95.0, 55.0), (20.0, 70.0)]
    cfg = SystemConfig()
    tr = FileTransport(os.path.join(OUT, "patrol"))
    ai = DroneAI(cfg, detector=ChangeDetector(z_threshold=3.5, label="vehicle"), transport=tr)
    ai.set_patrol_area(0, 120, 0, 80)
    sim = DroneSim(cfg.camera, SensorSuite(), texture=GroundTexture(objects=objects))
    log = run(ai, sim, 240, lambda t: OperatorCommand(t, mode=0))
    tr.close()
    summarise("1. Self-fly lawnmower patrol (GPS + compass + rangefinder), anomaly detector on", log, ai)
    # match detections to the true objects
    errs = {}
    for d in log["detections"]:
        dist = [math.hypot(d.north - n, d.east - e) for n, e in objects]
        k = int(np.argmin(dist))
        if dist[k] < 10:
            errs.setdefault(k, []).append(dist[k])
    for k, (n, e) in enumerate(objects):
        if k in errs:
            print(f"   object {k} at ({n:.0f},{e:.0f}) m: detected {len(errs[k])}x,"
                  f" median georeference error {np.median(errs[k]):.2f} m")
        else:
            print(f"   object {k} at ({n:.0f},{e:.0f}) m: not detected")
    print(f"   downlink written to {tr.dir}")


def scenario_gps_denied():
    for use_vo in (True, False):
        cfg = SystemConfig()
        cfg.estimator.use_visual_odometry = use_vo
        ai = DroneAI(cfg)
        ai.set_patrol_area(0, 150, 0, 100)
        sim = DroneSim(cfg.camera, SensorSuite(gps_outage=(40, 1e9)))

        def wind_shift(frame, out, s):  # velocity-sensor bias changes mid-outage
            if 119.97 < s.t < 120.03:
                s.s.velocity_bias = (0.35, 0.25)

        log = run(ai, sim, 300, lambda t: OperatorCommand(t, mode=0), on_step=wind_shift)
        summarise(f"2{'a' if use_vo else 'b'}. GPS lost at t=40 s for the rest of the flight, "
                  f"visual odometry {'ON' if use_vo else 'OFF'}", log, ai)


def scenario_manual_then_link_loss():
    cfg = SystemConfig()
    ai = DroneAI(cfg)
    sim = DroneSim(cfg.camera, SensorSuite())

    def operator(t):
        if t < 8:
            return OperatorCommand(t, up=0.8, mode=1)  # climb
        if t < 25:
            return OperatorCommand(t, forward=0.7, right=0.3, yaw=0.1, mode=1)
        if t < 30:
            return OperatorCommand(t, mode=1)  # release sticks
        return None  # radio link lost

    log = run(ai, sim, 120, operator)
    summarise("3. Manual flight (mode 1), then operator link lost at t=30 s", log, ai)
    tr = log["truth"][-1]
    print(f"   final true position: {math.hypot(tr[0], tr[1]):.1f} m from home, altitude {tr[2]:.1f} m")


if __name__ == "__main__":
    scenario_patrol_with_detection()
    scenario_gps_denied()
    scenario_manual_then_link_loss()

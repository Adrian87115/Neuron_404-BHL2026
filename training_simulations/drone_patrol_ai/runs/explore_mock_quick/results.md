# Exploration benchmark (mock, budget quick)

Task: explore new ground, don't crash. Evaluated on **DroneArena-explore-eval** (a layout no pilot trained on), 8 drones x 800 steps (5.3 drone-minutes per pilot), identical scenarios.

| Pilot | new ground m² / min | crashes / min | crashes (hit / drone / left) | map explored | m flown / min |
|---|---|---|---|---|---|
| Regular controller | 5310 | 0.56 | 3 (3 / 0 / 0) | 57 % | 296 |
| Fly brain (bottom camera) | 6306 | 1.50 | 8 (6 / 0 / 2) | 56 % | 374 |
| Fly brain 2 cameras + explore | 4869 | 0.94 | 5 (4 / 0 / 1) | 47 % | 301 |
| Teacher (knows the map) | 4938 | 0.00 | 0 (0 / 0 / 0) | 55 % | 284 |

Front-eye danger read-out, held-out R² (left / centre / right): -0.29 / 0.71 / 0.83

Training map: DroneArena-explore-train. Training time: 15.6 min.

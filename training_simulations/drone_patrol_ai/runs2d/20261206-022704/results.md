# 2D arena: stay alive and cover new ground (budget quick)

Unseen evaluation map **DroneArena-explore-eval**, 8 drones x 60 s, identical starts for every pilot. Learned pilots trained from scratch with PPO (150 iterations each, 6.9 min total).

| Pilot | new ground m²/min | crashes/min | mean life, s | map explored | m flown/min |
|---|---|---|---|---|---|
| Regular controller | 6662 | 1.62 | 23 | 76 % | 344 |
| Plain RL (MLP) | 8524 | 0.25 | 48 | 82 % | 499 |
| Fly brain (no front eye) | 8672 | 2.12 | 19 | 82 % | 449 |
| Fly brain (front eye) | 8474 | 0.12 | 53 | 83 % | 502 |
| Teacher (knows the map) | 6224 | 0.00 | 60 | 83 % | 322 |

Parameters (policy): Plain RL (MLP) 9094, Fly brain (no front eye) 422, Fly brain (front eye) 1190

Open **replay.html** in a browser to watch every pilot at every stage of training.

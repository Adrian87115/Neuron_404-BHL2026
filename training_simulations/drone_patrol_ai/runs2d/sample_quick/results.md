# 2D arena: stay alive and cover new ground (budget quick)

Unseen evaluation map **DroneArena-explore-eval**, 8 drones x 60 s, identical starts for every pilot. Learned pilots trained from scratch with PPO (150 iterations each, 2.5 min total).

| Pilot | new ground m²/min | crashes/min | mean life, s | map explored | m flown/min |
|---|---|---|---|---|---|
| Regular controller | 6662 | 1.62 | 23 | 76 % | 344 |
| Plain RL (MLP) | 9286 | 0.00 | 60 | 90 % | 468 |
| Fly brain (no front eye) | 8744 | 1.75 | 22 | 89 % | 445 |
| Fly brain (front eye) | 9406 | 0.12 | 53 | 86 % | 476 |
| Teacher (knows the map) | 6224 | 0.00 | 60 | 83 % | 322 |

Parameters (policy): Plain RL (MLP) 9094, Fly brain (no front eye) 422, Fly brain (front eye) 1190

Open **replay.html** in a browser to watch every pilot at every stage of training.

<!-- fireguard-ml-report -->
## FireGuard ML pipeline

❌ **Quality gate FAILED**: the model is rejected, merging is blocked.

Commit `e928e71` · [pipeline run](https://github.com/ysnbs/MLOPS-PFE-PROJECT/actions/runs/46299272152)

### Gate checks

| Check | Value | Threshold | Result |
|---|---|---|---|
| `recall.fire` | 0.6834 | 0.8 | ❌ |
| `recall.smoke` | 0.7907 | 0.7 | ✅ |
| `precision.fire` | 0.6333 | 0.6 | ✅ |
| `map50` | 0.7644 | 0.6 | ✅ |
| `latency.p95_ms` | 264.2 | 250 (cpu) | ❌ |
| `checksum.weights` | 1f608648f59a | 1f608648f59a | ✅ |
| `contract.io` | 15 | all | ✅ |

Compared with: no champion registered yet

**Latency** (cpu, 640 px): p50 166 ms · p95 264 ms · 5.6 img/s

**Data validation** passed; test set sha `a62253b18548`

<details><summary>Metrics and params vs <code>main</code></summary>

**Metrics**

| Path                 | Metric                  | origin/main                                                      | workspace                                                        | Change   |
|----------------------|-------------------------|------------------------------------------------------------------|------------------------------------------------------------------|----------|
| reports\gate.json    | champion                | skipped (FIREGUARD_SKIP_CHAMPION_CHECK=1)                        | no champion registered yet                                       | -        |
| reports\gate.json    | metrics.fire_precision  | 0.00626                                                          | 0.63335                                                          | 0.62708  |
| reports\gate.json    | metrics.fire_recall     | 0.01393                                                          | 0.68339                                                          | 0.66945  |
| reports\gate.json    | metrics.map50           | 0.00473                                                          | 0.7644                                                           | 0.75968  |
| reports\gate.json    | metrics.smoke_precision | 0.02269                                                          | 0.73887                                                          | 0.71618  |
| reports\gate.json    | metrics.smoke_recall    | 0.1027                                                           | 0.79069                                                          | 0.68799  |
| reports\gate.json    | mlflow_run_id           | 4b7436bb15eb474899b35c1333c76118                                 | 4c1ec95c62514455864c47d619030d09                                 | -        |
| reports\gate.json    | sha256                  | 3f79ecf671e8107aca94207d47f3b8392b959f82592b2613af70a39ab4a45f02 | 1f608648f59ab4c271216f683aa86de554153cdeb795f5cf49e96e89d5a13ade | -        |
| reports\train.json   | metrics/mAP50           | 0.00546                                                          | 0.76166                                                          | 0.7562   |
| reports\train.json   | metrics/mAP50-95        | 0.0017                                                           | 0.4467                                                           | 0.445    |
| reports\train.json   | metrics/precision       | 0.01788                                                          | 0.74858                                                          | 0.73069  |
| reports\train.json   | metrics/recall          | 0.05032                                                          | 0.69418                                                          | 0.64386  |
| reports\eval.json    | classes.fire.ap50       | 0.00037                                                          | 0.70696                                                          | 0.70659  |
| reports\eval.json    | classes.fire.ap50_95    | 0.00012                                                          | 0.37151                                                          | 0.37138  |
| reports\eval.json    | classes.fire.precision  | 0.00626                                                          | 0.63335                                                          | 0.62708  |
| reports\eval.json    | classes.fire.recall     | 0.01393                                                          | 0.68339                                                          | 0.66945  |
| reports\eval.json    | classes.smoke.ap50      | 0.00908                                                          | 0.82184                                                          | 0.81276  |
| reports\eval.json    | classes.smoke.ap50_95   | 0.00283                                                          | 0.50376                                                          | 0.50093  |
| reports\eval.json    | classes.smoke.precision | 0.02269                                                          | 0.73887                                                          | 0.71618  |
| reports\eval.json    | classes.smoke.recall    | 0.1027                                                           | 0.79069                                                          | 0.68799  |
| reports\eval.json    | map50                   | 0.00473                                                          | 0.7644                                                           | 0.75968  |
| reports\eval.json    | map50_95                | 0.00148                                                          | 0.43763                                                          | 0.43616  |
| reports\latency.json | mean_ms                 | 98.88858                                                         | 178.1131                                                         | 79.22452 |
| reports\latency.json | p50_ms                  | 98.9003                                                          | 166.2476                                                         | 67.3473  |
| reports\latency.json | p95_ms                  | 156.9155                                                         | 264.1647                                                         | 107.2492 |
| reports\latency.json | throughput_fps          | 10.11239                                                         | 5.61441                                                          | -4.49798 |

**Params**

| Path   | Param   | origin/main   | workspace   |
|--------|---------|---------------|-------------|

</details>

### Plots

**train: confusion_matrix_normalized**

![train: confusion_matrix_normalized](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/e928e710d777fb3e6c679de0b2c885b4af4b6ece/train-confusion_matrix_normalized.png?raw=true)

**train: labels**

![train: labels](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/e928e710d777fb3e6c679de0b2c885b4af4b6ece/train-labels.jpg?raw=true)

**train: results**

![train: results](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/e928e710d777fb3e6c679de0b2c885b4af4b6ece/train-results.png?raw=true)

**eval: BoxPR_curve**

![eval: BoxPR_curve](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/e928e710d777fb3e6c679de0b2c885b4af4b6ece/eval-BoxPR_curve.png?raw=true)

**eval: BoxR_curve**

![eval: BoxR_curve](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/e928e710d777fb3e6c679de0b2c885b4af4b6ece/eval-BoxR_curve.png?raw=true)

**eval: confusion_matrix_normalized**

![eval: confusion_matrix_normalized](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/e928e710d777fb3e6c679de0b2c885b4af4b6ece/eval-confusion_matrix_normalized.png?raw=true)


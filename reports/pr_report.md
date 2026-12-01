<!-- fireguard-ml-report -->
## FireGuard ML pipeline

❌ **Quality gate FAILED**: the model is rejected, merging is blocked.

Commit `cbd87aa` · [pipeline run](https://github.com/ysnbs/MLOPS-PFE-PROJECT/actions/runs/46630336993)

### Gate checks

| Check | Value | Threshold | Result |
|---|---|---|---|
| `recall.fire` | 0.72 | 0.8 | ❌ |
| `recall.smoke` | 0.8299 | 0.7 | ✅ |
| `precision.fire` | 0.6463 | 0.6 | ✅ |
| `map50` | 0.7888 | 0.6 | ✅ |
| `latency.p95_ms` | 403.3 | 250 (cpu) | ❌ |
| `checksum.weights` | cbe087b5fb21 | cbe087b5fb21 | ✅ |
| `contract.io` | 15 | all | ✅ |

Compared with: no champion registered yet

**Latency** (cpu, 640 px): p50 316 ms · p95 403 ms · 3.1 img/s

**Data validation** passed; test set sha `a62253b18548`

<details><summary>Metrics and params vs <code>main</code></summary>

**Metrics**

| Path                 | Metric                  | origin/main                                                      | workspace                                                        | Change    |
|----------------------|-------------------------|------------------------------------------------------------------|------------------------------------------------------------------|-----------|
| reports\latency.json | mean_ms                 | 98.88858                                                         | 325.95941                                                        | 227.07082 |
| reports\latency.json | p50_ms                  | 98.9003                                                          | 315.7608                                                         | 216.8605  |
| reports\latency.json | p95_ms                  | 156.9155                                                         | 403.3387                                                         | 246.4232  |
| reports\latency.json | throughput_fps          | 10.11239                                                         | 3.06787                                                          | -7.04452  |
| reports\eval.json    | classes.fire.ap50       | 0.00037                                                          | 0.72565                                                          | 0.72528   |
| reports\eval.json    | classes.fire.ap50_95    | 0.00012                                                          | 0.37929                                                          | 0.37917   |
| reports\eval.json    | classes.fire.precision  | 0.00626                                                          | 0.64634                                                          | 0.64008   |
| reports\eval.json    | classes.fire.recall     | 0.01393                                                          | 0.71996                                                          | 0.70603   |
| reports\eval.json    | classes.smoke.ap50      | 0.00908                                                          | 0.85185                                                          | 0.84277   |
| reports\eval.json    | classes.smoke.ap50_95   | 0.00283                                                          | 0.53344                                                          | 0.53061   |
| reports\eval.json    | classes.smoke.precision | 0.02269                                                          | 0.78511                                                          | 0.76242   |
| reports\eval.json    | classes.smoke.recall    | 0.1027                                                           | 0.82985                                                          | 0.72715   |
| reports\eval.json    | map50                   | 0.00473                                                          | 0.78875                                                          | 0.78402   |
| reports\eval.json    | map50_95                | 0.00148                                                          | 0.45637                                                          | 0.45489   |
| reports\gate.json    | champion                | skipped (FIREGUARD_SKIP_CHAMPION_CHECK=1)                        | no champion registered yet                                       | -         |
| reports\gate.json    | metrics.fire_precision  | 0.00626                                                          | 0.64634                                                          | 0.64008   |
| reports\gate.json    | metrics.fire_recall     | 0.01393                                                          | 0.71996                                                          | 0.70603   |
| reports\gate.json    | metrics.map50           | 0.00473                                                          | 0.78875                                                          | 0.78402   |
| reports\gate.json    | metrics.smoke_precision | 0.02269                                                          | 0.78511                                                          | 0.76242   |
| reports\gate.json    | metrics.smoke_recall    | 0.1027                                                           | 0.82985                                                          | 0.72715   |
| reports\gate.json    | mlflow_run_id           | 4b7436bb15eb474899b35c1333c76118                                 | 38eb79b3f81f47839f2004e5b90b00c7                                 | -         |
| reports\gate.json    | sha256                  | 3f79ecf671e8107aca94207d47f3b8392b959f82592b2613af70a39ab4a45f02 | cbe087b5fb21c2b0144dc19e475d6c0bcadf9a49b8f4a6bf271585de69799756 | -         |
| reports\train.json   | metrics/mAP50           | 0.00546                                                          | 0.79443                                                          | 0.78897   |
| reports\train.json   | metrics/mAP50-95        | 0.0017                                                           | 0.4674                                                           | 0.4657    |
| reports\train.json   | metrics/precision       | 0.01788                                                          | 0.78738                                                          | 0.76949   |
| reports\train.json   | metrics/recall          | 0.05032                                                          | 0.73129                                                          | 0.68097   |

**Params**

| Path   | Param   | origin/main   | workspace   |
|--------|---------|---------------|-------------|

</details>

### Plots

**train: confusion_matrix_normalized**

![train: confusion_matrix_normalized](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/cbd87aa981ae52e2824b7d3c28635ae9895ffa47/train-confusion_matrix_normalized.png?raw=true)

**train: labels**

![train: labels](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/cbd87aa981ae52e2824b7d3c28635ae9895ffa47/train-labels.jpg?raw=true)

**train: results**

![train: results](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/cbd87aa981ae52e2824b7d3c28635ae9895ffa47/train-results.png?raw=true)

**eval: BoxPR_curve**

![eval: BoxPR_curve](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/cbd87aa981ae52e2824b7d3c28635ae9895ffa47/eval-BoxPR_curve.png?raw=true)

**eval: BoxR_curve**

![eval: BoxR_curve](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/cbd87aa981ae52e2824b7d3c28635ae9895ffa47/eval-BoxR_curve.png?raw=true)

**eval: confusion_matrix_normalized**

![eval: confusion_matrix_normalized](https://github.com/ysnbs/MLOPS-PFE-PROJECT/blob/ml-reports/pr-reports/cbd87aa981ae52e2824b7d3c28635ae9895ffa47/eval-confusion_matrix_normalized.png?raw=true)


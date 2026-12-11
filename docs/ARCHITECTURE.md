# FireGuard : architecture du dépôt

Ce document décrit **chaque dossier et chaque fichier** du projet, ce qu'il fait,
et **comment les fichiers dépendent les uns des autres**. Le fonctionnement
pas à pas (commandes, procédures) est dans [PIPELINE.md](PIPELINE.md), le cas
d'usage et les objectifs dans [USE_CASE.md](USE_CASE.md).

## 1. Vue d'ensemble en 5 couches

| Couche | Rôle | Dossiers |
|---|---|---|
| **Données** | Jeu de données versionné, test figé | `data/`, `contracts/test_set_manifest.json`, `.dvc/` |
| **Pipeline ML** | Valider → entraîner → évaluer → gate → registry | `src/`, `main.py`, `dvc.yaml`, `config/`, `reports/` |
| **Service** | API FastAPI qui sert le modèle (+ métriques, job de dérive) | `serving/`, `Dockerfile`, `requirements/serving*`, `requirements/drift*` |
| **Plateforme** | Cluster k3d, Argo CD, Sealed Secrets, monitoring (Prometheus, Grafana, Loki) | `infra/` |
| **Déploiement GitOps** | Chart Helm + applications Argo CD staging/prod | `deploy/` |

Autour : `tests/` (tests unitaires), `scripts/` (commandes PowerShell),
`.github/workflows/` (CI/CD), `docs/` (documentation).

### Ce qui est hors de Git

| Emplacement | Contenu | Géré par |
|---|---|---|
| `data/fireguard/` | 21 527 images + labels (2,9 Go) | DVC (`data/fireguard.dvc`) |
| `models/base/yolo11s.pt` | poids YOLO pré-entraînés | DVC (`models/base/yolo11s.pt.dvc`) |
| `models/candidate/` | modèle entraîné + `model_card.json` | DVC (sortie de l'étape `train`) |
| `reports/plots/` | graphiques train/éval | DVC (sorties de `train` et `evaluate`) |
| `reports/drift_reference.csv` | référence de dérive (split val vu par le candidat) | DVC (sortie de `drift_reference`) |
| `runs/` | sorties brutes d'Ultralytics | brouillon, ignoré |
| `build/model/` | modèle exporté pour l'image Docker | `main.py export-model` |
| `venv/` | environnement Python de dev | local |
| `C:\mlops\dvc-cache`, `C:\mlops\dvc-remote` | cache et remote DVC | DVC |
| `C:\mlops\mlflow\` | base MLflow (runs + registry) + artefacts | serveur MLflow |
| `C:\mlops\venv\` | venv épinglé du runner CI | `scripts/setup_mlops.ps1` |
| `C:\mlops\sealed-secrets\` | **clé** de chiffrement Sealed Secrets (à protéger) | `scripts/cluster.ps1` |
| `C:\mlops\secrets\` | clés d'API en clair par environnement | `scripts/seal_secret.ps1` |
| `C:\mlops\trivy-cache\` | base de vulnérabilités Trivy | `scripts/build_image.ps1` |

## 2. Arborescence commentée

```text
fire_detect_model/
├── main.py                      Point d'entrée CLI : une commande par étape/outil (voir §3)
├── dvc.yaml                     Pipeline DVC : validate_data → train → evaluate / drift_reference → gate
├── dvc.lock                     (créé au 1er `dvc repro`) hash exact de chaque entrée/sortie
├── pyproject.toml               Config ruff (lint), vulture (code mort), pytest
├── requirements.txt             Dépendances directes du venv de dev
├── requirements.lock            Versions exactes du venv de dev (Windows, torch CUDA)
├── Dockerfile                   Images API (base → model) et job de dérive (drift-base → drift)
├── .dockerignore                Liste blanche : seuls les fichiers copiés par le Dockerfile
├── .trivyignore.yaml            Exceptions Trivy (vide ; politique : raison + expiration ≤ 90 j)
├── .pre-commit-config.yaml      Mêmes contrôles qu'en CI avant chaque commit
├── .gitignore / .gitattributes  Fichiers exclus de Git / fins de ligne
├── .dvcignore                   Ignore les *.cache d'Ultralytics dans les données
├── CLAUDE.md                    Règles de travail dans ce dépôt (pour Claude Code)
│
├── .claude/settings.json        Hook : ruff --fix + format après chaque édition .py
├── .dvc/config                  Cache partagé C:\mlops\dvc-cache, remote C:\mlops\dvc-remote
│
├── config/
│   └── config.yaml              SOURCE UNIQUE des paramètres : données, modèle, entraînement,
│                                évaluation (seuil d'alerte 0.25), gates, MLflow
│
├── contracts/
│   ├── model_contract.yaml      Contrat E/S du modèle : tâche, classes, tailles d'entrée, sorties
│   └── test_set_manifest.json   Empreinte SHA-256 de chaque image/label du test figé
│
├── data/
│   ├── fireguard.dvc            Pointeur DVC vers data/fireguard (hash md5 du dossier)
│   └── fireguard.yaml           Définition du dataset pour Ultralytics (chemins relatifs, classes)
│
├── models/base/
│   └── yolo11s.pt.dvc           Pointeur DVC vers les poids pré-entraînés
│
├── reports/                     Résultats du pipeline (JSON suivis par Git = métriques DVC)
│   ├── data_validation.json     Sortie de validate_data : comptes, erreurs, hash du test
│   ├── train.json               Sortie de train : métriques finales sur val
│   ├── eval.json                Sortie de evaluate : précision/rappel par classe au seuil, mAP
│   ├── latency.json             Sortie de evaluate : latence CPU p50/p95, débit
│   ├── gate.json                Sortie de gate : verdict + chaque contrôle avec son seuil
│   ├── drift_reference.json     Sortie de drift_reference : sha256 du modèle et du CSV, moyennes
│   └── pr_report.md             (CI) commentaire de PR rendu par src/pr_report.py
│
├── src/                         CODE DU PIPELINE (package Python)
│   ├── config.py                load_config(), resolve_path(), ROOT_DIR
│   ├── paths.py                 TOUS les chemins (candidate, rapports, contrat, plots, build)
│   ├── utils.py                 sha256, JSON, int_keys, load_card, collect_plots, git/dvc lineage
│   ├── dataset.py               Splits, extensions d'images, list_images, parse_label_line
│   ├── tracking.py              MLflow : connect, resume_run, registry_client
│   ├── contract.py              Vérifie un modèle contre contracts/model_contract.yaml
│   ├── data_prepare.py          Téléchargement Kaggle (ingest) + nettoyage des labels
│   ├── data_checks.py           ÉTAPE validate_data : labels, images, fuite, test figé
│   ├── train.py                 ÉTAPE train : YOLO + suivi MLflow + model_card.json
│   ├── evaluate.py              ÉTAPE evaluate : métriques au seuil d'alerte + latence CPU
│   ├── gates.py                 ÉTAPE gate : décision accepter/rejeter le modèle
│   ├── registry.py              register (→ @candidate) et promote (→ @champion) dans MLflow
│   ├── release.py               export-model : registry MLflow → build/model (+ release.json)
│   ├── tuning.py                tune : recherche Optuna sur un sous-ensemble stratifié train/val
│   ├── features.py              Caractéristiques par image (taille, luminosité, contraste, boîtes) :
│   │                            UNE implémentation pour le log de l'API et la référence de dérive
│   ├── drift_reference.py       ÉTAPE drift_reference : features du split val (jamais test) + vérif
│   ├── inference.py             infer : prédiction en ligne de commande
│   └── pr_report.py             CI : rapport de PR, images, statut `quality-gate`
│
├── serving/                     API FASTAPI (copiée dans l'image Docker)
│   ├── settings.py              Paramètres lus depuis l'env (FIREGUARD_*), clé d'API
│   ├── schemas.py               Schémas Pydantic des réponses (Detection, Metadata, Ready…)
│   ├── model.py                 Chargement du modèle : vérif sha256 + auto-test du contrat
│   ├── app.py                   create_app() : /health, /ready, /metadata, /predict, /dashboard, /metrics, auth X-API-Key
│   ├── metrics.py               Métriques Prometheus (registre par app) + ligne JSON par prédiction
│   ├── drift.py                 Job de dérive (CronJob, image drift) : Loki → Evidently → Pushgateway
│   └── static/                  Dashboard caméra (HTML/CSS/JS sans CDN) : webcam → /predict → boîtes + alerte
│
├── monitoring/                  SUPERVISION LOCALE (Docker Compose, sans cluster)
│   ├── docker-compose.yml       Prometheus + Grafana (images épinglées par digest, ports sur 127.0.0.1)
│   ├── prometheus.yml           Cible scrapée : l'API sur l'hôte (host.docker.internal:8000/metrics)
│   ├── grafana/                 Datasource Prometheus (uid prometheus) + dashboard "FireGuard API"
│   └── README.md                Lancement, liens et requêtes PromQL utiles
│
├── requirements/                VERROUS DE L'IMAGE ET DE LA CI (avec hash)
│   ├── serving.in               Dépendances de l'API (torch CPU, opencv headless…)
│   ├── serving-overrides.txt    Retire opencv-python et nvidia-ml-py tirés par ultralytics
│   ├── serving.txt              Verrou Linux avec hash → installé dans l'image Docker
│   ├── drift.in / drift.txt     Dépendances du job de dérive (Evidently, sans torch) → image drift
│   ├── test.in                  Dépendances des tests (sans torch)
│   └── test.txt                 Verrou avec hash → installé par ci.yml
│
├── tests/                       TESTS UNITAIRES (pytest, sans GPU ni torch)
│   ├── test_pipeline.py         Config, dataset, nettoyage/validation des labels, test figé
│   ├── test_gates.py            Logique du gate, métriques au seuil, contrat de sortie
│   ├── test_dvc_deps.py         dvc.yaml liste bien tous les src/*.py importés par chaque étape
│   ├── test_pr_report.py        Rendu du commentaire de PR
│   ├── test_release.py          Export d'un modèle + vérif sha256
│   ├── test_tuning.py           Échantillon stratifié, sous-ensembles sans test, score, empreinte
│   ├── test_serving.py          API : codes HTTP, auth, limites, refus des poids altérés
│   ├── test_metrics.py          /metrics sans clé, compteurs, labels = gabarits de route, ligne JSON
│   ├── test_drift.py            Features partagées, étape drift_reference (modèle factice), job de dérive (Loki simulé)
│   ├── test_locks.py            Verrous : torch CPU, pas de nvidia, tout est hashé
│   └── test_deploy.py           Chart Helm, Argo CD, NetworkPolicy, RBAC, secrets scellés, monitoring
│
├── scripts/                     COMMANDES (PowerShell, depuis la racine du dépôt)
│   ├── setup_mlops.ps1          Crée C:\mlops (cache, remote, MLflow) et le venv du runner
│   ├── start_mlflow.ps1         Démarre le serveur MLflow sur 127.0.0.1:5000
│   ├── lock_deps.ps1            Régénère requirements/serving.txt et test.txt (uv, hash)
│   ├── build_image.ps1          export-model → docker build → Trivy → smoke test (+ image drift)
│   ├── smoke_test_container.ps1 Teste un conteneur local (lecture seule, 401/413/415…)
│   ├── cluster.ps1              up | status | down | backup-key | restore-key du cluster k3d
│   ├── publish_image.ps1        Pousse fireguard-api:vN (et fireguard-drift:vN) vers le registry du cluster
│   ├── seal_secret.ps1          Génère la clé d'API et l'écrit chiffrée dans values-<env>.yaml
│   ├── release.ps1              Change image.tag de staging/prod (prod : seulement après staging)
│   ├── smoke_test_env.ps1       Teste staging ou prod via l'ingress (avec la clé d'API)
│   ├── vulture_whitelist.py     Noms que vulture ne voit pas utilisés (vide)
│   └── hooks/ruff_on_edit.py    Le hook Claude Code appelé par .claude/settings.json
│
├── infra/                       PLATEFORME LOCALE (Terraform + k3d)
│   ├── README.md                Choix techniques, accès Argo CD, dépannage
│   ├── k3d/cluster.yaml         Cluster : 1 serveur + 1 agent, registry :5005, ingress :8080
│   └── terraform/
│       ├── cluster/             Pile 1 : crée/supprime le cluster k3d (local-exec)
│       │   ├── main.tf / variables.tf / outputs.tf / versions.tf
│       └── platform/            Pile 2 : tout ce qui tourne DANS le cluster
│           ├── providers.tf     Providers kubernetes + helm (lisent le kubeconfig de la pile 1)
│           ├── namespaces.tf    staging, prod (+ quotas, LimitRange, Pod Security restricted)
│           ├── argocd.tf        Argo CD + projet bootstrap + application racine (app-of-apps)
│           ├── sealed-secrets.tf Contrôleur Sealed Secrets
│           ├── monitoring.tf    kube-prometheus-stack, Loki, Alloy, Pushgateway, dashboard (ns monitoring)
│           ├── values/kube-prometheus-stack.yaml, loki.yaml, alloy.yaml, pushgateway.yaml
│           ├── dashboards/fireguard-api.json  Dashboard Grafana « FireGuard API » (provisionné)
│           ├── manifests/argocd-default-project.yaml  Verrouille le projet `default` d'Argo CD
│           ├── values/argocd.yaml / argocd-bootstrap.yaml.tftpl  Valeurs des charts
│           └── .terraform.lock.hcl  Versions exactes des providers
│
├── deploy/                      ÉTAT DÉSIRÉ GITOPS (lu par Argo CD sur `main`)
│   ├── README.md                Flux release / rollback
│   ├── argocd/apps/
│   │   ├── project.yaml         Projet `fireguard` : quels types, quels namespaces, quel dépôt
│   │   ├── fireguard-staging.yaml  Application → chart + values-staging.yaml → ns staging
│   │   └── fireguard-prod.yaml     Application → chart + values-prod.yaml → ns prod
│   └── helm/fireguard-api/      Chart Helm de l'API
│       ├── Chart.yaml / values.yaml (défauts sûrs)
│       ├── values-staging.yaml  Tag d'image de staging + clé d'API scellée de staging
│       ├── values-prod.yaml     Tag d'image de prod + clé d'API scellée de prod (2 réplicas)
│       └── templates/           deployment, service, serviceaccount, ingress, networkpolicy,
│                                sealedsecret, pdb, servicemonitor, prometheusrule,
│                                drift-cronjob (CronJob + PVC + NetworkPolicy), _helpers.tpl, NOTES.txt
│
├── .github/workflows/           CI/CD
│   ├── ci.yml                   Tests unitaires (cloud GitHub), à chaque push/PR
│   ├── ml-pipeline.yml          Pipeline ML sur le runner GPU : branche yassine et main
│   ├── pr-report.yml            Poste le rapport ML à l'ouverture d'une PR
│   ├── container.yml            Build des images `base` et `drift-base` + scans Trivy (images, requirements/, requirements.lock)
│   └── infra.yml                terraform fmt/validate, helm lint, kubeconform, promtool, JSON du dashboard
│
└── docs/
    ├── USE_CASE.md              Cas d'usage, dataset, test figé, objectifs (gates)
    ├── PIPELINE.md              Mode d'emploi : commandes, CI, image, cluster, sécurité
    ├── MONITORING.md            Métriques, dashboards, alertes, dérive, accès Grafana/Prometheus/Loki
    └── ARCHITECTURE.md          Ce document
```

## 3. `main.py` : quelle commande appelle quel module

| Commande `python main.py …` | Module | Lancée par |
|---|---|---|
| `ingest` | `src/data_prepare.py` | toi (une fois, pour récupérer Kaggle) |
| `clean-labels` | `src/data_prepare.py` | toi (après modification des données) |
| `freeze-test-set` | `src/data_checks.py` | toi (changement volontaire du test) |
| `validate-data` | `src/data_checks.py` | `dvc repro` (étape `validate_data`) |
| `train` | `src/train.py` | `dvc repro` (étape `train`) |
| `evaluate` | `src/evaluate.py` | `dvc repro` (étape `evaluate`) |
| `gate` | `src/gates.py` | `dvc repro` (étape `gate`) |
| `drift-reference` | `src/drift_reference.py` | `dvc repro` (étape `drift_reference`) |
| `register` | `src/registry.py` | CI après merge sur `main` |
| `promote N` | `src/registry.py` | toi (décision de mise en prod) |
| `export-model --ref …` | `src/release.py` | `scripts/build_image.ps1` |
| `infer --source …` | `src/inference.py` | toi (test manuel) |
| `tune [--trials --epochs --study]` | `src/tuning.py` | toi (la nuit, ~8 h ; hors DVC) |

`src/pr_report.py` n'est pas dans `main.py` : la CI l'appelle directement
(`python -m src.pr_report render|status|comment`).

## 4. Dépendances entre modules Python

Flèche = « importe ». Les modules du bas sont la base partagée (règle de
`CLAUDE.md` : on les réutilise au lieu de réécrire).

```mermaid
graph TD
    main[main.py] --> data_prepare & data_checks & train & evaluate & gates & registry & release & inference & drift_reference

    subgraph Étapes du pipeline
        data_checks[data_checks.py]
        train[train.py]
        evaluate[evaluate.py]
        gates[gates.py]
        drift_reference[drift_reference.py]
    end
    subgraph Outils
        data_prepare[data_prepare.py]
        registry[registry.py]
        release[release.py]
        inference[inference.py]
        pr_report[pr_report.py]
    end
    subgraph Base partagée
        config[config.py]
        paths[paths.py]
        utils[utils.py]
        dataset[dataset.py]
        tracking[tracking.py]
        contract[contract.py]
        features[features.py]
    end
    subgraph API
        app[serving/app.py] --> smodel[serving/model.py] & schemas[serving/schemas.py] & settings[serving/settings.py] & smetrics[serving/metrics.py]
        smodel --> schemas & settings
        smetrics --> schemas
    end
    subgraph Job de dérive
        sdrift[serving/drift.py]
    end

    gates --> evaluate & data_checks & contract
    train & evaluate & gates & registry & release --> tracking
    data_checks & data_prepare & evaluate --> dataset
    train & evaluate & gates & registry & release & inference & pr_report & data_checks & contract --> utils
    train & evaluate & gates & registry & release & inference & pr_report & data_checks & contract --> paths
    smodel --> contract & utils & paths
    app & smetrics & drift_reference --> features
    drift_reference --> dataset & utils & paths
    registry & release --> drift_reference
    sdrift --> utils & paths
    settings --> paths
    utils --> paths --> config
    dataset & data_prepare & inference & train & evaluate & data_checks --> config
```

Points importants :

- **`paths.py`** est la seule source des chemins : un fichier déplacé = une ligne à changer.
- **`tracking.py`** est le seul endroit qui parle à MLflow (connexion, reprise d'un run, registry).
- **`contract.py`** est partagé entre le **gate** (avant d'enregistrer un modèle) et l'**API**
  (auto-test au démarrage) : le modèle servi respecte forcément le contrat vérifié.
- **`serving/`** n'importe que 5 fichiers de `src/` (`config`, `paths`, `utils`, `contract`,
  `features`) : ce sont les seuls copiés dans l'image Docker, qui ne contient ni MLflow ni code
  d'entraînement. L'image `drift` contient `serving/drift.py`, Evidently et `config`/`paths`/`utils`,
  mais ni torch ni l'API.
- **`features.py`** est partagé entre l'**API** (ligne de log par prédiction) et l'étape
  **drift_reference** : la référence et la production sont calculées par le même code.
- `tests/test_dvc_deps.py` vérifie automatiquement que `dvc.yaml` déclare tous ces imports.

## 5. Flux de données du pipeline ML (`dvc.yaml`)

```mermaid
graph LR
    D[(data/fireguard)] --> V
    M[(contracts/test_set_manifest.json)] --> V
    C[config/config.yaml] -. params .-> V & T & E & G
    V[validate_data<br/>data_checks.py] --> R1[reports/data_validation.json]
    R1 --> T
    D --> T
    B[(models/base/yolo11s.pt)] --> T
    T[train<br/>train.py] --> MC[(models/candidate<br/>best.pt + model_card.json)]
    T --> R2[reports/train.json + plots/train]
    T -. run, métriques, artefacts .-> MLF[(MLflow)]
    MC --> E[evaluate<br/>evaluate.py]
    D --> E
    E --> R3[reports/eval.json<br/>latency.json + plots/eval]
    E -. métriques test .-> MLF
    R3 --> G[gate<br/>gates.py]
    MC --> G
    K[contracts/model_contract.yaml] --> G
    MLF -. métriques du @champion .-> G
    G --> R4[reports/gate.json]
    G -. tag gate=passed/failed .-> MLF
    MC --> DR[drift_reference<br/>drift_reference.py]
    D --> DR
    DR --> R5[reports/drift_reference.csv + .json]
    R5 --> REG
    R4 --> REG[register<br/>registry.py, CI sur main]
    REG -. version + @candidate .-> MLF
```

- Chaque étape ne se relance que si une de ses entrées change ; `dvc.lock` garde les hash.
- Le **gate** est relancé à chaque fois (`always_changed`), car le champion vit dans MLflow,
  hors de la vue de DVC.
- `register` et `promote` sont **volontairement hors de DVC** : reconstruire un ancien commit
  ne doit jamais modifier le registry ni la production.

## 6. Du modèle à la production

```mermaid
graph LR
    MLF[(MLflow registry<br/>vN @champion)] -->|export-model, vérif sha256| BM[build/model]
    BM -->|docker build --target model| IMG[fireguard-api:vN]
    IMG -->|Trivy + smoke test| OK{OK ?}
    OK -->|non| DEL[tag supprimé]
    OK -->|oui| PUB[publish_image.ps1<br/>registry k3d :5005]
    PUB --> RS[release.ps1 -Env staging<br/>values-staging.yaml]
    RS -->|PR + merge sur main| ARGO[Argo CD]
    ARGO -->|sync| STG[namespace staging]
    STG -->|smoke_test_env.ps1| RP[release.ps1 -Env prod<br/>values-prod.yaml]
    RP -->|PR + merge| ARGO
    ARGO -->|sync| PRD[namespace prod]
    PRD -.->|rollback = git revert| ARGO
```

Dans le cluster, une version de l'API se compose de :

- `values-<env>.yaml` → **quel** tag d'image tourne et la clé d'API **scellée** ;
- `templates/sealedsecret.yaml` → le contrôleur Sealed Secrets le déchiffre en `Secret`,
  monté en fichier dans le pod (`FIREGUARD_API_KEY_FILE`) ;
- `templates/networkpolicy.yaml` → seul Traefik (ingress) peut joindre le port http, seul
  Prometheus (namespace `monitoring`) le port des métriques ;
- `templates/servicemonitor.yaml`, `prometheusrule.yaml`, `drift-cronjob.yaml` → scrape, alertes
  et job de dérive (voir [MONITORING.md](MONITORING.md)) ;
- `deploy/argocd/apps/project.yaml` → limite ce qu'Argo CD a le droit de créer.

## 7. CI/CD : qui déclenche quoi

| Événement | Workflow | Machine | Fichiers utilisés |
|---|---|---|---|
| tout push / PR | `ci.yml` | cloud GitHub | `requirements/test.txt`, `tests/` |
| push sur `yassine` | `ml-pipeline.yml` | ton PC (runner GPU) | `scripts/setup_mlops.ps1`, `dvc.yaml`, `src/pr_report.py` |
| PR `yassine` → `main` ouverte | `pr-report.yml` | cloud | `reports/pr_report.md`, `src/pr_report.py` |
| merge sur `main` | `ml-pipeline.yml` | ton PC | `dvc.yaml` (gate), `main.py register` |
| push/PR sur l'image ou les dépendances | `container.yml` | cloud | `Dockerfile`, `serving/`, `requirements/`, `requirements.lock`, `.trivyignore.yaml` |
| push/PR sur l'infra | `infra.yml` | cloud | `infra/`, `deploy/` |
| `main` change dans `deploy/` | Argo CD (pas GitHub) | cluster k3d | `deploy/argocd/apps/`, `deploy/helm/` |

Le statut **`quality-gate`** posé par `ml-pipeline.yml` est celui qui bloque le merge
d'une PR dont le modèle est rejeté (une fois la protection de `main` activée).

## 8. Où modifier quoi

| Je veux… | Fichier | Effet |
|---|---|---|
| changer un hyperparamètre | `config/config.yaml` (`training:`) | réentraînement au prochain `dvc repro` |
| changer un seuil de qualité | `config/config.yaml` (`gates:`) | seul le gate est relancé |
| changer le seuil d'alerte | `config/config.yaml` (`evaluation.confidence`) | réévaluation + gate |
| ajouter des données | `data/fireguard/` puis `dvc add` | tout le pipeline |
| changer le test (volontairement) | `freeze-test-set` + commit du manifest | tout le pipeline |
| changer l'API | `serving/` | nouvelle image (`build_image.ps1`) |
| mettre une version en staging/prod | `values-staging.yaml` / `values-prod.yaml` via `release.ps1` | Argo CD déploie |
| revenir en arrière | `git revert` du commit de release | Argo CD redéploie l'ancienne version |
| ajouter une dépendance à l'image | `requirements/serving.in` puis `lock_deps.ps1` | nouveau verrou avec hash |
| changer la taille du cluster / les quotas | `infra/k3d/cluster.yaml`, `infra/terraform/platform/namespaces.tf` | `cluster.ps1 up` |
| changer un seuil d'alerte | `values.yaml` / `values-<env>.yaml` (`monitoring.alerts`) | Argo CD met à jour la PrometheusRule |
| activer le job de dérive | `values-<env>.yaml` (`drift.enabled`) après `publish_image.ps1` | CronJob créé par Argo CD |
| modifier le dashboard Grafana | `infra/terraform/platform/dashboards/fireguard-api.json` | `cluster.ps1 up` |

# KUHASA: Fog Shield

**Connection-risk intelligence for two-train journeys in North Indian winter fog.**
Winter Hacks 2026 · WeMakeDevs × AWS Builder Center

> **Live demo:** [KUHASA](https://nu2f7om5ih.execute-api.ap-south-1.amazonaws.com/) · [Scenario Studio](https://nu2f7om5ih.execute-api.ap-south-1.amazonaws.com/demo)
> **Demo video (under 3 minutes):** _add the public/unlisted YouTube link here_
> **Built on AWS:** API Gateway · Lambda · DynamoDB · SNS · EventBridge · Amazon Bedrock · Amazon Polly · CloudFront + S3 · Cedar (AWS open source) · AWS CDK

**Core thesis:** the risk engine calculates. Cedar enforces policy. Amazon Bedrock explains the calculated facts; it never decides.

![KUHASA passenger view](docs/screenshots/passenger-view.png)

| Scenario Studio (demo harness) |
| --- |
| ![KUHASA Scenario Studio](docs/screenshots/scenario-studio.png) |

## The problem

It is 3:00 AM at a fog-bound North Indian junction. A passenger's first train is running late, the onward train will not wait, and the last train-status update is 45 minutes old. A single "you have 3 minutes" number is either falsely reassuring or needlessly alarming when the data behind it is stale.

**Who it is for:** the overnight transfer passenger at a fog-belt junction (Kanpur Central, Lucknow, Ambala, New Delhi, Prayagraj, Agra) deciding whether to trust their connection, and whether to move to a seeded alternative now.

## What KUHASA does

Given two legs of a journey, KUHASA tracks **both** trains, including how old each leg's update is, and returns one of four states:

| Status | Meaning | What the passenger sees |
| --- | --- | --- |
| **SAFE** | Fresh data, low miss risk (< 35%) | "Your connection is on track." |
| **WATCH** | Miss risk 35–44% with fresh data | "Monitor this transfer closely." |
| **ALERT** | Cedar policy denies the recommendation (high risk, stale-data moderate risk, or negative expected slack) | "Consider an alternative train" + the earliest eligible seeded fallback |
| **UNCERTAIN** | Missing/expired (> 60 min) or invalid critical input; risk is not calculated | "Confirm connection status with station staff." |

Seven reproducible fixtures cover the state space: `safe`, `watch`, `high_risk`, `patchy`, `missed`, `onward_delay`, `uncertain`.

In the passenger view the **journey board and connection verdict sit together above the fold**, followed by the train pickers, a clear **Extra time to change platforms** control, and the evidence sections. Each train shows the age of its last update (older updates widen uncertainty instead of making the estimate look more certain), and the probability distribution lives inside the expandable **Technical notes** section. On ALERT, the next action and simulated backup train appear directly in the verdict card.

Changing the incoming train, onward destination, time-of-day fog profile, or extra platform-change time re-evaluates a fresh backend result immediately. Pair exploration (`POST /api/pair/evaluate`) is **stateless**: it computes a result without creating or mutating a shared journey row and never triggers an alert or SNS side effect, so two visitors checking the same pair cannot affect each other. Each browser tab gets its own isolated demo journey (`demo-<16 hex>`); opening `/demo` directly bootstraps that tab's session on first load. In Scenario Studio, fixture switches and the self-check sit below the passenger verdict, and the decision trace / raw JSON stay collapsed as a secondary tool for reviewers.

**Tell my family:** a **Share with family** button next to the verdict sends a read-only `/share/<journey_id>` link (Web Share API, or a WhatsApp link / copy fallback) that shows the route, status, miss risk, data freshness, and backup train, and refreshes every 60 seconds. Tracked journeys are read with the side-effect-free `GET /api/journey/{id}`; stateless what-if pairs are shared as `/share/pair?l1=…&l2=…&fog=…&buf=…` and re-run `POST /api/pair/evaluate`, so sharing never creates or mutates a journey row.

The UI also ships with an English/हिंदी toggle, a low-light "3 AM" view, a live freshness countdown, and periodic re-evaluation every 60 seconds while viewing the default passenger journey. Origin departure time is shown only when supplied by journey data; it is omitted rather than defaulted.

### One walk-through: PATCHY

Varanasi → Kanpur Central (CNB) → New Delhi, 45-minute scheduled gap, 12-minute minimum transfer buffer, so usable slack is 33 minutes.

- Incoming train 12559 is reported **+30 min** late, but its last update is **45 minutes old**.
- The risk engine widens the incoming leg's uncertainty (`σ = 8.0 + 0.25 × 45`). Expected slack is still +3 min, yet miss risk rises to **44.3%**.
- Cedar's `stale-data-moderate-risk` rule fires (`max_leg_stale_mins > 30 && risk_percentage > 40`) and denies `RecommendConnection`. Status becomes **ALERT**.
- KUHASA selects the earliest seeded service departing at or after the 90th-percentile arrival estimate plus buffer: the simulated 04:40 Delhi-bound express.
- An SNS notification is published only on this status transition; re-evaluating the same ALERT state does not send a duplicate email.

## The hard part: when to trust an estimate and when to alert

1. **Uncertainty grows with staleness.** `σ_leg = base_sd + 0.25 × age_mins`, `Δσ = √(σ₁² + σ₂² − 2ρσ₁σ₂)`, `P(miss) = 1 − Φ((slack − Δμ) / Δσ)`. The seven fixtures use `ρ = 0`; fog profiles pass a positive shared-fog `ρ` (0.15–0.50) and the response also returns the independent-leg risk for comparison.
2. **Data quality is checked before any probability.** Updates older than 60 min (or missing critical inputs) bypass the risk engine entirely and return UNCERTAIN — never a reassuring SAFE.
3. **Deterministic Cedar safety gates.** `backend/policies.cedar` contains three independent `forbid` rules and one `permit`:

   | Rule | Condition | Example |
   | --- | --- | --- |
   | `negative-expected-slack` | `expected_slack_mins < 0` | MISSED (89.6%) |
   | `high-miss-probability` | `risk_percentage >= 45` | HIGH_RISK (46.7%) |
   | `stale-data-moderate-risk` | `max_leg_stale_mins > 30 && risk_percentage > 40` | PATCHY (44.3%) |

   Context values are integers for Cedar: expected slack and risk are floored (44.99% floors to 44 and does not trip `>= 45`; any negative slack floors to ≤ −1), while max staleness is ceiled (30.01 min becomes 31 and trips `> 30`). The policy file, thresholds, and rule-name mapping are generated from one set of constants in `backend/cedar_guard.py`.
4. **Verifiable fallback selection.** On ALERT, `pick_fallback` chooses the earliest seeded hub service departing at or after `scheduled_leg1_arrival + (μ₁ + 1.282 × σ₁) + transfer_buffer`, excluding the original onward train.
5. **Alerts only on meaningful transitions.** `ALERT#` history records only status changes; SNS uses a DynamoDB conditional update so a repeated ALERT/UNCERTAIN evaluation does not re-notify. Returning to SAFE/WATCH clears the claim. If `sns.publish` fails, the claim is reverted and logged so a later evaluation retries instead of silently losing the alert.
6. **Bedrock labels itself honestly.** The explanation response carries `explanation_source: "bedrock" | "template"`. The technical notes show "Bedrock Nova Lite" only when Nova Lite actually produced the displayed text and it passed a deterministic output check (length, required closing sentence, status and percentage consistency), using short connect/read timeouts and no retry storm. Otherwise they show "Template fallback". The passenger verdict uses a separate deterministic reason. Explanations are cached by a hash of the exact facts. The explanation cannot change risk, Cedar outcomes, or the fallback.

## Architecture at a glance

```text
                         ┌──────────────────────────────────────────────────────┐
  Browser (React + Vite) │  Passenger view  /  Scenario Studio (/demo)          │
  CloudFront + S3        │  journey board + verdict above the fold              │
                         └───────────────────────┬──────────────────────────────┘
                                                 │ same-origin /api/*
                                                 ▼
                                   ┌───────────────────────────┐
                                   │ API Gateway (HTTP API)    │
                                   └─────────────┬─────────────┘
                                                 ▼
                 ┌──────────────────────────────────────────────────────────────┐
                 │ AWS Lambda (container image): FastAPI + Mangum               │
                 │  /api/journey, /api/trains, /api/pair/evaluate (stateless),  │
                 │  /api/verify, /api/health                                     │
                 │                                                              │
                 │  data-quality gate ─▶ risk engine ─▶ Cedar policy gate       │
                 │                                     │                        │
                 │                                     ├─▶ fallback selection   │
                 │                                     └─▶ explanation          │
                 │                                          ├─ Bedrock Nova Lite │
                 │                                          └─ template fallback │
                 └───────┬───────────────────────┬──────────────────┬───────────┘
                         │                       │                  │
                         ▼                       ▼                  ▼
              ┌──────────────────┐   ┌──────────────────┐   ┌──────────────────┐
              │ DynamoDB         │   │ Amazon SNS topic │   │ Amazon Bedrock   │
              │ journeys, latest │   │ alert email on   │   │ Nova Lite        │
              │ evaluation,      │   │ status transition│   │ (explanation    │
              │ ALERT# history   │   │ (confirmed subs) │   │ only)           │
              └──────────────────┘   └──────────────────┘   └──────────────────┘
                         ▲
                         │ evaluate every 5 minutes
              ┌──────────┴────────────────────────────┐
              │ EventBridge rule ─▶ worker Lambda     │
              │ (same container image, handler.py)    │
              │ failure retries x2 ─▶ SQS DLQ         │
              │                         └─▶ CloudWatch │
              │                             alarm       │
              └───────────────────────────────────────┘
```

Request flow for the main passenger decision: `GET /api/trains` and `GET /api/journey/demo-1` load the seeded journey; any picker or **Extra time to change platforms** change sends one `POST /api/pair/evaluate`, which runs data-quality checks → risk engine → Cedar → fallback → explanation (Bedrock or template) and returns the updated verdict. The tracked journey's `POST /api/journey/{id}/fixture/{name}` / evaluate path records `ALERT#` transitions and publishes to SNS only when status changes class; the pair explorer has no persistence or publishing side effects.

## Where AWS fits

| AWS service / open-source tool | Job in KUHASA | Where in the repo |
| --- | --- | --- |
| **AWS CDK (Python)** | Defines and deploys the whole stack | `infra/kuhasa_stack.py` |
| **Amazon API Gateway (HTTP API)** | Public HTTPS entry point to the FastAPI app | `infra/kuhasa_stack.py` |
| **AWS Lambda (container images)** | Runs the FastAPI API (Mangum) and the scheduled evaluation worker; includes the `cedarpy` Cedar engine. Two-week log retention; separate error alarms. | `backend/Dockerfile`, `backend/app.py`, `backend/handler.py` |
| **Amazon DynamoDB** | Single-table store for journeys, latest evaluation, and `ALERT#` transition history | `backend/storage.py` |
| **Amazon SNS** | Publishes an email alert on a new ALERT/UNCERTAIN transition | `backend/handler.py` (`publish`), topic subscription via CDK `alert_email` context |
| **Amazon EventBridge** | Evaluates the default journey every 5 minutes, including while nobody has the page open; failed invocations retry twice then land in an SQS dead-letter queue with a CloudWatch alarm | `KuhasaPeriodicEval` rule, `KuhasaWorkerDlq`, `KuhasaWorkerDlqAlarm` in `infra/kuhasa_stack.py` |
| **Amazon Bedrock (Nova Lite)** | Writes the 2–3 sentence passenger explanation from verified JSON facts only; validated output, facts-hash cache, deterministic template fallback | `backend/explain.py` |
| **Amazon Polly (neural voice Kajal)** | Reads the passenger verdict aloud in English (`en-IN`) or Hindi (`hi-IN`) for the **Listen** button; `POST /api/speak` caps text at 400 characters and returns base64 MP3, and the browser falls back to built-in speech synthesis when Polly is unavailable (local mode, `DISABLE_POLLY=1`, or an error) | `backend/app.py` (`/api/speak`) |
| **Amazon CloudFront + Amazon S3** | Hosts the built React app and proxies `/api/*` to API Gateway on the same origin (SPA fallback for `/demo`) | `KuhasaSiteDistribution` / `KuhasaSiteBucket` in `infra/kuhasa_stack.py` |
| **Cedar (AWS open source, via `cedarpy`)** | Deterministic forbid/permit policy evaluation | `backend/policies.cedar`, `backend/cedar_guard.py` |

**Local mode (no AWS account):** FastAPI + an in-memory/JSON table + an in-memory SNS stub + the deterministic template explanation. `/api/health` reports `"local"` vs `"aws"`, and the UI labels local notifications as "logged locally" rather than delivered. The production code path is the same; only the storage/SNS/Bedrock adapters differ. The **Listen** / **सुनें** button in the verdict reads the deterministic verdict (status, miss risk, backup train) aloud in the selected language, so a passenger on a dark, noisy platform does not have to read the screen; locally it uses the browser's speech synthesis.

## Repository layout

```text
backend/            FastAPI app, risk engine, data quality, Cedar guard, Bedrock explainer, fixtures, tests
  app.py            API endpoints incl. /api/verify self-check, Mangum handler
  handler.py        Core evaluate(), transition-only history, SNS claim/publish/revert, EventBridge Lambda handler
  risk_engine.py    Bivariate-normal miss-probability model with optional shared-fog correlation
  data_quality.py   Freshness bands and the UNCERTAIN data gate
  cedar_guard.py    Single-source thresholds, generated policy, cedarpy evaluation
  explain.py        Bedrock Nova Lite with short timeouts, output validation, cache, template fallback
  observability.py  Structured JSON log lines for CloudWatch Logs Insights
  seed.py           15 fog-belt corridors, destination-matched hub fallbacks, fog profiles, 7 fixtures
  storage.py        DynamoDB adapter, locked/atomic local JSON adapters
  conftest.py       Per-test isolated temp tables and SNS stubs
  test_engine.py    Deterministic fixtures check
  test_api.py       End-to-end API, transition, dedupe, verify and explanation-source tests
  test_invariants.py  Policy boundaries, risk model, seed integrity, Bedrock validation/cache, alert lifecycle
  test_api_hardening.py  Session isolation, validation, side-effect-free GETs, pair/fog/buffer behavior
frontend/           React 18 + Vite + Tailwind passenger app and Scenario Studio (/demo)
  src/api.js        API base (VITE_API_URL) used by every request
  src/session.js    Per-tab isolated demo session id
  src/utils/        Formatting, i18n (English/Hindi), deterministic reason copy
  src/components/   Verdict, route board, evidence, distribution chart, fallback, alerts, how-it-works, studio, modal, error boundary
  src/**/__tests__  Vitest + Testing Library behavior tests
.github/workflows/  CI: backend fixtures/pytest + frontend tests/build
infra/              AWS CDK app (Lambda containers, API Gateway, DynamoDB, SNS, EventBridge+DLQ, alarms, CloudFront + S3)
docs/screenshots/   README screenshots
DEMO.md             Under-three-minute demo video runbook and script
```

## Run locally

```bash
# 1. Backend (Python 3.10+; 3.12 matches the Lambda image)
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
cd backend && python test_engine.py && python -m pytest -q && cd ..
# starts API at http://127.0.0.1:8000 (local storage + template explanation)
DISABLE_BEDROCK=1 uvicorn app:app --app-dir backend --port 8000

# 2. Frontend (separate terminal)
cd frontend
npm ci
npm run dev        # http://localhost:5173  ( /demo for Scenario Studio )
```

`DISABLE_BEDROCK=1` is optional locally: without it the backend tries Bedrock with default AWS credentials, short timeouts, and falls back to the template (clearly labelled). Local state is stored in `backend/local_state.json` (gitignored); tests use per-test temporary files and never touch it. Demo Mode creates `demo-<16 hex>` per browser tab; opening `/demo` directly resets that tab's session on load, and the EventBridge worker and passenger default use `demo-1`. `POST /api/journey/<id>/reset` restores SAFE and clears that journey's alerts and local SNS log. What-if pair changes from the passenger controls call the stateless `POST /api/pair/evaluate` and do not create or mutate stored journeys or alerts.

The untouched `demo-1` SAFE baseline simulates a feed refresh every 15 minutes when read or evaluated. Changed scenarios retain their actual simulated update ages, including expired data. The passenger board hides estimated times when the data quality gate blocks the estimate.

## Deploy to AWS (CDK)

**Prerequisites:** AWS CLI v2 configured with credentials, Docker running, Node 18+ with `npm`, Python 3.10+ (3.12 recommended), and AWS CDK v2 CLI (`npm install -g aws-cdk`). In the target region (default `us-east-1`), enable **Amazon Nova Lite** model access in Amazon Bedrock so explanations come from Bedrock; the app falls back safely to the template if access is missing.

```bash
# 1. Build the frontend into frontend/dist (CDK uploads it to S3)
cd frontend && npm ci && npm run build && cd ..

# 2. Install CDK dependencies and deploy
cd infra
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cdk bootstrap
cdk deploy -c alert_email=you@example.com
```

The stack prints five outputs: **`LiveUrl`** (CloudFront HTTPS URL for the whole app — frontend + `/api/*` proxy), `ApiUrl` (API Gateway endpoint), `TableName`, `TopicArn`, and `WorkerDlqArn` (dead-letter queue for failed scheduled evaluations). Confirm the SNS email subscription that arrives in your inbox before recording the demo.

### API Gateway hosting fallback

If CloudFront creation is unavailable, the app can serve its built frontend through the same regional API Gateway endpoint. This option packages Python 3.12 Linux dependencies as a Lambda ZIP and requires no Docker installation. Build the frontend first, then run from the repository root

```bash
python3 infra/package_lambda.py --with-frontend
cd infra
cdk deploy KuhasaFogShieldGatewayStack -c lambda_zip=true -c gateway_frontend=true -c host_frontend=false
```

Use the target account and region for CDK bootstrap and deployment. The fallback prints its API Gateway HTTPS endpoint as `LiveUrl`. It has no CloudFront CDN. Rebuild the package after changing frontend or backend code.

The current Mumbai deployment uses the APAC Nova Lite inference profile. AWS returned `ValidationException: Operation not allowed` during verification, so explanations currently use the deterministic template. Check account access and inference quotas with AWS Support before relying on Bedrock-generated explanations.

- Use `CDK_DEFAULT_REGION=us-east-1 cdk deploy ...` to pick a region explicitly; set `CDK_DEFAULT_ACCOUNT` if needed.
- Deploy API only (skip frontend hosting): `cdk deploy -c host_frontend=false` (requires `frontend/dist` only when hosting is enabled).
- Host the frontend separately (for example AWS Amplify Hosting): build with `VITE_API_URL=<ApiUrl>` and add an SPA rewrite `/demo` (and unknown paths) → `/index.html` 200.
- Tear everything down: `cdk destroy`.

The EventBridge worker evaluates the default journey every 5 minutes; repeated identical facts hit the explanation cache, but updates may call Bedrock Nova Lite. Usage is tiny but not zero. Lambda error alarms and the worker DLQ alarm are created in CloudWatch without notification actions, so check them in the console.

## Honesty notes

1. **Simulated data:** all timetables, delays, update ages, and fallback options are seeded fixtures. No live IRCTC, NTES, IMD, or other railway feed is used, and no seat availability is implied.
2. **Demo assumptions:** thresholds and SD values (`base_sd = 8.0` min, `+0.25` min per minute of update age, 45% Cedar deny threshold, 35% WATCH threshold) are demo assumptions, not calibrated railway standards.
3. **Correlation caveat:** fog typically affects both legs simultaneously, so delays may be positively correlated. The model supports `delay_correlation` and the fog profiles pass illustrative positive values, which shrink `Var(D1 − D2)` and push probabilities further from 50% in either direction. These correlations are demo assumptions, not calibrated from railway data; the seven fixtures intentionally use `ρ = 0`.
4. **Bedrock scope:** Nova Lite writes explanations only and cannot alter risk, Cedar policy outcomes, or fallbacks. The `explanation_source` field and UI badge show whether Bedrock or the deterministic template produced the text.
5. **SNS scope:** "Dispatched to SNS" means `sns.publish` was accepted on a status transition into ALERT/UNCERTAIN; email delivery is subject to SNS/email provider behaviour, and transitions within the same alert class (ALERT → ALERT) do not re-notify. Local mode logs notifications in memory and is labelled "logged locally".

## Tests and verification

```bash
cd backend
python test_engine.py    # 7/7 deterministic fixtures, exact Cedar reason sets
python -m pytest -q      # 50 tests: API flow, isolation, boundaries, seed integrity, Bedrock validation, alert retries and feed freshness
cd ../frontend
npm test                 # Vitest + Testing Library: reasons, dropdowns, components, accessibility, app session flow
npm run build            # production bundle
```

The same checks run in `.github/workflows/ci.yml` on every push and pull request.

`POST /api/verify` (and the **Run Sweep** button in Scenario Studio) re-runs all seven fixtures against the engine and Cedar and returns a PASS/FAIL row per fixture, including the exact fired rule names. In Scenario Studio, PATCHY must show only `stale-data-moderate-risk` and HIGH RISK must show only `high-miss-probability`.

## AI tools used

- OpenCode AI coding agent (DeepSeek V4.1 Flash) — implementation, code review, and infrastructure changes.

## License

MIT — see [LICENSE](LICENSE).

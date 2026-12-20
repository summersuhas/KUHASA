# KUHASA · Fog Shield

**Know whether your next train connection is still safe to attempt.**

KUHASA helps passengers navigating winter fog in North India assess a two-train journey. It weighs delays on both legs, the age of each update and the time needed to change platforms, then explains the connection risk and shows a backup when appropriate.

[**Open live app**](https://nu2f7om5ih.execute-api.ap-south-1.amazonaws.com/) · [**Explore Scenario Studio**](https://nu2f7om5ih.execute-api.ap-south-1.amazonaws.com/demo) · [**Watch demo video**](https://youtu.be/jVyF3o9NoWM) · [Run locally](#run-locally)

Built for **Winter Hacks 2026 · WeMakeDevs × AWS Builder Center**.

![KUHASA passenger view showing the journey board and connection verdict](docs/screenshots/passenger-view.png)

## Demo video

[![Watch the KUHASA Fog Shield demo video on YouTube](https://img.youtube.com/vi/jVyF3o9NoWM/maxresdefault.jpg)](https://youtu.be/jVyF3o9NoWM)

## The problem

A passenger arrives at a fog-bound junction with a delayed incoming train and an onward train to catch. The last update may be 45 minutes old. A precise countdown can hide how little is actually known.

KUHASA makes that uncertainty visible. The passenger sees the connection verdict, the freshness of both updates and a practical next action. English and Hindi support, a low-light view and spoken verdicts help on a dark platform.

## Try the experience

1. Open the [passenger view](https://nu2f7om5ih.execute-api.ap-south-1.amazonaws.com/). Change the incoming train, onward destination or extra platform-change time to see the verdict update.
2. Open [Scenario Studio](https://nu2f7om5ih.execute-api.ap-south-1.amazonaws.com/demo) and select **PATCHY**. The incoming update is 45 minutes old. The model estimates a 44.3% miss risk and the policy flags the stale-data risk.
3. Select **UNCERTAIN** to see what happens when critical data is missing or expired. Use **Run Sweep** to verify all seven scenarios.
4. Try **हिंदी**, **Listen** or **Share with family** on the passenger verdict.

![Scenario Studio with selectable scenarios and verification controls](docs/screenshots/scenario-studio.png)

### Reading the verdict

| Status | Meaning | Passenger action |
| --- | --- | --- |
| **SAFE** | Low estimated miss risk with usable data | Continue monitoring the journey |
| **WATCH** | Elevated estimated risk | Watch for updates and allow time to transfer |
| **ALERT** | A policy rule blocks the recommendation | Review the suggested simulated backup |
| **UNCERTAIN** | Critical data is missing, invalid or too old | Confirm the connection with station staff |

The seven fixtures cover safe, watch, high risk, patchy data, missed connection, onward delay and uncertain data. Exploring a train pair is stateless and does not send alerts. Tracked journeys can publish an SNS notification when their status changes into ALERT or UNCERTAIN.

## How the decision works

1. **Check data quality.** Missing or invalid critical inputs and updates older than 60 minutes return UNCERTAIN before a probability is calculated.
2. **Estimate risk.** A normal delay model accounts for the incoming and onward delays, transfer buffer, update age and an illustrative shared-fog correlation. Older updates widen uncertainty.
3. **Apply Cedar policy.** Negative expected slack, high miss probability or moderate risk with stale data can block a recommendation.
4. **Explain and act.** The app selects an eligible seeded backup on ALERT. Amazon Bedrock can explain the calculated facts, with a validated template fallback. The model cannot change the verdict or select the backup.

The model computes expected slack as the scheduled gap minus the transfer buffer and the difference between expected delays. Miss probability is the upper tail of the delay-difference distribution at the available slack. The policy uses a 45% high-risk threshold and an additional rule for risk above 40% when an update is more than 30 minutes old. These are demo assumptions.

## AWS architecture

```mermaid
flowchart TD
    U[Passenger browser] --> G[API Gateway]
    G --> A[Lambda · FastAPI]
    A --> Q[Data quality and risk engine]
    Q --> C[Cedar policy]
    C --> F[Backup selection and verdict]
    F --> B[Bedrock explanation or template]
    A <--> D[(DynamoDB)]
    A --> P[Amazon Polly]
    A --> S[Amazon SNS]
    E[EventBridge · every 5 minutes] --> W[Worker Lambda]
    W <--> D
    W --> S
    W -. failed invocations .-> L[SQS dead-letter queue]
```

The current Mumbai deployment serves the React app and API through API Gateway and Lambda. CDK also supports an optional S3 and CloudFront frontend. The scheduled worker evaluates the default tracked journey, with conditional writes to prevent duplicate notifications and a dead-letter queue for failed invocations.

| Service | Role |
| --- | --- |
| API Gateway and Lambda | HTTPS entry point, FastAPI application and scheduled worker |
| DynamoDB | Journey state, latest verdict and status-change history |
| EventBridge and SNS | Periodic evaluation and transition notifications |
| Amazon Bedrock | Optional explanation generation from calculated facts |
| Amazon Polly | Spoken English and Hindi verdicts, with browser speech fallback |
| AWS CDK | Infrastructure, permissions, monitoring and deployment |

**Deployment note.** Bedrock access was blocked in the current AWS account during verification, so the app uses its deterministic explanation template. The interface identifies the explanation source. Polly is available with a browser fallback. SNS email delivery requires a confirmed subscription.

## Run locally

Requirements are Python 3.10+ and Node.js 18+ with npm. Python 3.12 matches the deployed Lambda runtime.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
DISABLE_BEDROCK=1 uvicorn app:app --app-dir backend --port 8000
```

In a second terminal

```bash
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173 or http://localhost:5173/demo. Local mode uses local storage and notification stubs. No AWS account is required.

## Verify

```bash
cd backend
python test_engine.py
python -m pytest -q
cd ../frontend
npm test
npm run build
```

CI runs the engine checks, backend tests, frontend tests and production build. Scenario Studio’s **Run Sweep** checks the expected status and Cedar rules for each fixture.

## Deploy

The Docker-free path packages Linux Python dependencies into a Lambda ZIP. Configure AWS CLI credentials and install the AWS CDK v2 CLI before deploying. CDK creates billable resources.

```bash
cd frontend && npm ci && npm run build && cd ..
python3 infra/package_lambda.py --with-frontend
cd infra
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export CDK_DEFAULT_REGION=ap-south-1
cdk bootstrap
cdk deploy -c lambda_zip=true -c gateway_frontend=true -c host_frontend=false
```

Use the intended AWS account and region for bootstrap and deployment. The stack outputs the live URL and API URL. To enable email notifications, add `-c alert_email=you@example.com` to the deploy command and confirm the SNS subscription. Rebuild the frontend and Lambda package after code changes.

## Repository map

```text
backend/           FastAPI, risk model, Cedar policy, AWS adapters and tests
frontend/          React passenger view, Scenario Studio and UI tests
infra/             AWS CDK stack and Lambda packaging
docs/screenshots/  Product screenshots
DEMO.md            Demo recording runbook
```

Key entry points are [the API](backend/app.py), [risk model](backend/risk_engine.py), [Cedar guard](backend/cedar_guard.py), [explanations](backend/explain.py) and [CDK stack](infra/kuhasa_stack.py).

## Scope and limitations

- Timetables, delays, update ages and backup services are simulated. KUHASA does not connect to IRCTC, NTES or live weather feeds and does not verify seat availability.
- Risk thresholds, uncertainty and fog correlations are illustrative. They have not been calibrated against railway operations data.
- The passenger verdict is decision support. Station staff and official railway information remain the source for operational decisions.
- SNS acceptance does not guarantee email delivery. Local notifications are logged locally.

## AI tools and license

OpenCode (DeepSeek V4.1 Flash) assisted with implementation, review and infrastructure changes. KUHASA is released under the [MIT License](LICENSE).

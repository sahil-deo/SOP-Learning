# SOP: Production Deployment & Rollback (Version 2)

## 1. Required CI Checks
Every production deployment must pass unit tests, linter checks, and a clean container build on the `main` branch. Deploying directly from feature branches is strictly prohibited.

## 2. Canary Rollout Percentage
All production releases must follow a two-stage canary rollout: 5% traffic first, then 25% traffic, before promoting to 100% of production traffic.

## 3. Canary Soak Window
Each canary stage must soak for at least 20 minutes (40 minutes total soak) while the deploying engineer monitors error rates, p95 latency, and memory usage.

## 4. Automatic Rollback Triggers
Initiate an immediate rollback if HTTP 5xx error rates exceed 0.5% (tightened from 1.0%), p95 latency increases by more than 25% above baseline, or container restarts exceed 2 per pod.

## 5. Deployment Freeze Windows
Production deployments are frozen on Fridays all day (starting Thursday 6:00 PM) and during the last 2 business days of each quarter unless an emergency hotfix is approved by the CTO or VP of Engineering.

## 6. Post-Deploy Verification
After reaching 100% traffic, the deploying engineer must verify the `/healthz` endpoint, confirm zero new critical alerts, and post the release SHA in `#deployments`.

# SOP: Production Deployment & Rollback (Version 1)

## 1. Required CI Checks
Every production deployment must pass unit tests, linter checks, and a clean container build on the `main` branch. Deploying directly from feature branches is strictly prohibited.

## 2. Canary Rollout Percentage
All production releases must start with a 10% canary rollout before shifting 100% of production traffic.

## 3. Canary Soak Window
Canary deployments must soak for at least 15 minutes while the deploying engineer monitors error rates and p95 latency in the observability dashboard.

## 4. Automatic Rollback Triggers
Initiate an immediate rollback if HTTP 5xx error rates exceed 1.0% or p95 latency increases by more than 40% above the 7-day baseline during the soak window.

## 5. Deployment Freeze Windows
Production deployments are frozen on Fridays after 2:00 PM local time and during major company-wide customer events unless approved by the VP of Engineering.

## 6. Post-Deploy Verification
After reaching 100% traffic, the deploying engineer must verify the `/healthz` endpoint, confirm zero new critical alerts, and post the release SHA in `#deployments`.

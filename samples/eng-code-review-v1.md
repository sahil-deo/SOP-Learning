# SOP: Code Review & Pull Request Standards (Version 1)

## 1. Pull Request Size Limit
Pull requests should stay under 400 lines of changed code (excluding generated lockfiles and snapshots). Larger changes must be split into stacked or incremental PRs.

## 2. Reviewer Response SLA
Assigned reviewers must provide an initial review within 1 business day (8 working hours). Urgent hotfix PRs tagged `P0` must be reviewed within 1 hour.

## 3. Security & Database Migration Sign-Off
Any PR modifying authentication, IAM permissions, payment logic, or database schema migrations requires explicit approval from a Staff Engineer or the Security team before merging.

## 4. Automated Test Coverage Rule
All new business logic and bug fixes must include automated unit or integration tests. PRs that decrease repository test coverage or skip existing tests without a linked tracking ticket will be rejected.

## 5. Merge Policy
PRs require at least 1 approving review (2 for core infrastructure repos), zero unresolved review comments, and squash-merge into `main` with a clear commit summary.

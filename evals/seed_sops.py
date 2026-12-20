"""Seed the 6 Sales, Marketing, and Engineering sample SOPs directly into data/store.json."""
import concurrent.futures
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import config, workflows
from app.store import store

SEED_PLAN = [
    ("Enterprise Deal Discount & Approval", "Sales", ["sales-deal-discount-v1.md", "sales-deal-discount-v2.md"]),
    ("CRM Pipeline Hygiene & Lead Handoff", "Sales", ["sales-crm-hygiene-v1.md"]),
    ("Campaign Launch & Brand Compliance", "Marketing", ["marketing-campaign-launch-v1.md", "marketing-campaign-launch-v2.md"]),
    ("Social Media & Crisis Response", "Marketing", ["marketing-social-crisis-v1.md"]),
    ("Production Deployment & Rollback", "Engineering", ["eng-prod-deployment-v1.md", "eng-prod-deployment-v2.md"]),
    ("Code Review & Pull Request Standards", "Engineering", ["eng-code-review-v1.md"]),
]


def seed_one(admin: dict, title: str, category: str, files: list[str]) -> dict:
    existing = next((s for s in store.list("sops") if s["title"].lower() == title.lower()), None)
    if existing and existing["latest_version"] >= len(files):
        return {"title": title, "category": category, "version": existing["latest_version"], "status": "skipped (already exists)"}

    t0 = time.time()
    sop = existing
    start_idx = sop["latest_version"] if sop else 0
    for filename in files[start_idx:]:
        path = os.path.join(ROOT, "samples", filename)
        with open(path, "rb") as f:
            data = f.read()
        print(f"[seed] Publishing {title} ({filename})...", flush=True)
        res = workflows.publish_sop(admin, title, filename, data, "", sop, category=category)
        sop = store.get("sops", res["id"])
    elapsed = round(time.time() - t0, 1)
    print(f"[seed] Done: {title} -> v{sop['latest_version']} ({category}) in {elapsed}s", flush=True)
    return {"title": title, "category": category, "version": sop["latest_version"], "elapsed_s": elapsed, "status": "published"}


if __name__ == "__main__":
    admin = next((u for u in store.list("users") if u["role"] == "admin"), None)
    if not admin:
        raise RuntimeError("No admin user found in store.json; start the server once to seed the admin.")
    print(f"Seeding 6 SOPs into {config.LOCAL_DATA_PATH} using {config.AI_PROVIDER} / {config.AI_MODEL}...", flush=True)
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(seed_one, admin, title, cat, files) for title, cat, files in SEED_PLAN]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    print("\nSummary:")
    for r in sorted(results, key=lambda x: (x["category"], x["title"])):
        print(f" - [{r['category']}] {r['title']} (v{r['version']}): {r['status']}")

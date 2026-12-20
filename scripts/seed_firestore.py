"""One-off migration script to seed Cloud Firestore from a local data/store.json file.

Usage:
    python scripts/seed_firestore.py --project <PROJECT_ID> [--database "(default)"] [--input data/store.json] [--all] [--dry-run]
"""
import argparse
import json
import os
import sys

# Ensure repo root is importable when invoked as `python scripts/seed_firestore.py`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.store import FirestoreStore

DEFAULT_COLLECTIONS = ("sops", "sop_versions", "lessons")


def seed_firestore(
    input_path: str,
    project: str | None = None,
    database: str = "(default)",
    collections: tuple[str, ...] | None = DEFAULT_COLLECTIONS,
    dry_run: bool = False,
    store: FirestoreStore | None = None,
) -> dict[str, int]:
    with open(input_path, encoding="utf-8") as f:
        data = json.load(f)

    target_cols = tuple(data.keys()) if collections is None else tuple(c for c in collections if c in data)
    counts: dict[str, int] = {}

    if not dry_run and store is None:
        store = FirestoreStore(project=project, database=database)

    for col in target_cols:
        docs = data.get(col) or {}
        counts[col] = 0
        for doc_id, doc in docs.items():
            if not dry_run:
                store.put(col, doc_id, doc)
            counts[col] += 1

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed Cloud Firestore from local JSON store.")
    parser.add_argument("--input", default="data/store.json", help="Path to local store.json (default: data/store.json)")
    parser.add_argument("--project", default=os.getenv("GOOGLE_CLOUD_PROJECT", ""), help="GCP project ID")
    parser.add_argument("--database", default=os.getenv("FIRESTORE_DATABASE", "(default)"), help="Firestore database ID")
    parser.add_argument("--all", action="store_true", help="Migrate all collections (default: sops, sop_versions, lessons)")
    parser.add_argument("--dry-run", action="store_true", help="Print document counts without writing to Firestore")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: input file not found: {args.input}", file=sys.stderr)
        return 1

    counts = seed_firestore(
        input_path=args.input,
        project=args.project or None,
        database=args.database,
        collections=None if args.all else DEFAULT_COLLECTIONS,
        dry_run=args.dry_run,
    )
    prefix = "[DRY RUN] Would write" if args.dry_run else "Wrote"
    total = sum(counts.values())
    for col, n in counts.items():
        print(f"{prefix} {n} document(s) -> {col}")
    print(f"Total: {total} document(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

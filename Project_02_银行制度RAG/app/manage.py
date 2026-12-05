"""Load the full dataset and publish the SQLite index in one transaction."""

import argparse
import json

from .config import DATA_DIR, DB_PATH, MODEL
from .index import build_index, state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("ensure", "reindex", "state"))
    args = parser.parse_args()
    current = state(DB_PATH)
    model_available = MODEL and MODEL.health().get("embedding")
    needs_initial_index = not current["ready"] or (model_available and not current["vector_dimensions"])
    if args.command == "reindex" or args.command == "ensure" and needs_initial_index:
        if args.command == "reindex" and MODEL and not model_available:
            raise SystemExit("Configured embedding worker is down. Existing index preserved.")
        current = build_index(DB_PATH, DATA_DIR, MODEL.embed if model_available else None)
    print(json.dumps(current, ensure_ascii=False))


if __name__ == "__main__":
    main()

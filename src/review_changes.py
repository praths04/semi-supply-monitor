"""
Review changes the pipeline flagged but can't judge on its own, one at a time.

For each open review it shows the evidence (what differs, and how the numbers moved in the
months both pulls share), asks the person why it happened, applies the decision, and
appends it to docs/decision_log.md.

Usage:
    python src/review_changes.py fed_capacity
"""

import sys

from config import load_source
from reviews import CHOICES, decide, describe, gather_evidence, open_reviews


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python src/review_changes.py <source>")
    cfg = load_source(sys.argv[1])
    items = open_reviews(cfg["name"])
    if not items:
        print(f"No open reviews for {cfg['name']}.")
        return

    for review in items:
        evidence = gather_evidence(review, cfg)
        print("\n" + describe(review, evidence))
        print("\nWhy did it change?")
        for key, text in CHOICES.items():
            print(f"  {key}) {text}")
        choice = input("Choice: ").strip()
        while choice not in CHOICES:
            choice = input(f"Please type one of {', '.join(CHOICES)}: ").strip()
        note = input("Note (optional" + (", required" if choice == "3" else "") + "): ").strip()
        while choice == "3" and not note:
            note = input("Please say what changed: ").strip()

        link = review.get("link")
        outcome = decide(review, choice, note, evidence, link)
        if outcome["closed"]:
            print(f"  Config updated and review closed. Logged in docs/decision_log.md.")
        elif outcome["files"]:
            print("  Review stays open. Evidence written to:")
            for f in outcome["files"]:
                print(f"    {f}")
        else:
            print("  Nothing changed. Review stays open.")


if __name__ == "__main__":
    main()

#!/bin/sh
# Idempotently create standard issue workflow labels on the current GitHub repository.
set -eu

gh label create "decision" --color "D93F0B" --description "Requires human decision before implementation starts" --force
gh label create "P1"       --color "B60205" --description "Priority 1: blocking current milestone or critical invariant" --force
gh label create "P2"       --color "FBCA04" --description "Priority 2: planned for current/next milestone" --force
gh label create "P3"       --color "0E8A16" --description "Priority 3: nice-to-have or future milestone" --force
gh label create "size: S"  --color "C2E0C6" --description "Small, localized single-PR change" --force
gh label create "size: M"  --color "FEF2C0" --description "Medium change (design note recommended)" --force
gh label create "size: L"  --color "F9D0C4" --description "Large / multi-PR wave (design note + wave plan required)" --force

echo "Standard workflow labels synced."

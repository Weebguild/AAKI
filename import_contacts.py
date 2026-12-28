"""Import Google Contacts CSV into AAKI's private contacts.json (git-ignored).

Usage:
    .venv\\Scripts\\python.exe import_contacts.py "C:\\path\\to\\contacts.csv"
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
CONTACTS_PATH = ROOT_DIR / "contacts.json"


def _clean_number(raw: str) -> str:
    # Google CSV sometimes separates multiple numbers in one cell with " ::: "
    first = raw.split(":::")[0].strip()
    cleaned = "".join(ch for ch in first if ch.isdigit() or ch == "+")
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    return cleaned if len(digits) >= 7 else ""


def _build_name(row: dict[str, str]) -> str:
    parts = [
        (row.get("First Name") or "").strip(),
        (row.get("Middle Name") or "").strip(),
        (row.get("Last Name") or "").strip(),
    ]
    full = " ".join(p for p in parts if p)
    if full:
        return full
    nick = (row.get("Nickname") or "").strip()
    if nick:
        return nick
    org = (row.get("Organization Name") or "").strip()
    return org


def import_csv(csv_path: Path) -> tuple[int, int]:
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    existing: dict[str, str] = {}
    if CONTACTS_PATH.exists():
        try:
            loaded = json.loads(CONTACTS_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = {str(k): str(v) for k, v in loaded.items()}
        except Exception:
            existing = {}

    added = 0
    skipped = 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = _build_name(row)
            if not name:
                skipped += 1
                continue
            numbers: list[tuple[str, str]] = []
            for idx in (1, 2, 3, 4):
                raw_val = (row.get(f"Phone {idx} - Value") or "").strip()
                if not raw_val:
                    continue
                for part in raw_val.split(":::"):
                    num = _clean_number(part)
                    if num and num not in [n for _, n in numbers]:
                        label = (row.get(f"Phone {idx} - Label") or "").strip()
                        numbers.append((label, num))
            if not numbers:
                skipped += 1
                continue

            # Save primary number under exact name
            primary_num = numbers[0][1]
            if name not in existing:
                added += 1
            existing[name] = primary_num

            # Save any extra numbers with their label (e.g. "Mom (Work)")
            for n_idx, (label, num) in enumerate(numbers[1:], 2):
                suffix = label if label else f"{n_idx}"
                key = f"{name} ({suffix})"
                if key not in existing:
                    added += 1
                existing[key] = num

    sorted_contacts = dict(sorted(existing.items(), key=lambda kv: kv[0].lower()))
    CONTACTS_PATH.write_text(
        json.dumps(sorted_contacts, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return added, skipped


def main() -> int:
    if len(sys.argv) < 2:
        print('Usage: python import_contacts.py "C:\\path\\to\\contacts.csv"')
        return 1
    added, skipped = import_csv(Path(sys.argv[1]).expanduser())
    total = len(json.loads(CONTACTS_PATH.read_text(encoding="utf-8")))
    print(f"Imported cleanly -> added/new={added}, skipped(no name/number)={skipped}, total={total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

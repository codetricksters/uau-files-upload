import csv
import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "output"

BACKUP_FILE = BASE_DIR / "backup_files.txt"
SERVER_FILE = BASE_DIR / "server_files.txt"
DATABASE_FILE = BASE_DIR / "database_files.csv"

BACKUP_PREFIX = "/mnt/c/Users/LeonardoAlvesdeOlive/Hy Brazil Energia S.A/Data Science - BackupUAU/"
SERVER_PREFIX = "\\\\Gamma-fls-01\\uau\\1938\\#Arquivos\\"
DB_PREFIX = "\\\\gblcloud-sql2\\uau\\1938\\#Arquivos\\"

FLAT_FILE_REMAP_PREFIX = "SISTEMAS/Arquivos UAU/"


def normalize(path: str) -> str:
    return path.strip().replace("\\", "/").lower()


def load_backup() -> dict[str, str]:
    paths = {}
    prefix_lower = BACKUP_PREFIX.lower()
    with open(BACKUP_FILE, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.rstrip("\n")
            if not raw.strip():
                continue
            norm = normalize(raw)
            if norm.startswith(prefix_lower):
                rel = raw.strip()[len(BACKUP_PREFIX):]
            else:
                rel = raw.strip()

            if "/" not in rel and "\\" not in rel:
                rel = FLAT_FILE_REMAP_PREFIX + rel

            key = normalize(rel)
            if key not in paths:
                paths[key] = raw.strip()
    return paths


def load_server() -> dict[str, str]:
    paths = {}
    prefix_lower = normalize(SERVER_PREFIX)
    with open(SERVER_FILE, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.rstrip("\n")
            if not raw.strip():
                continue
            norm = normalize(raw)
            if norm.startswith(prefix_lower):
                rel = raw.strip()[len(SERVER_PREFIX):]
            else:
                rel = raw.strip()
            key = normalize(rel)
            if key not in paths:
                paths[key] = raw.strip()
    return paths


def load_database() -> dict[str, str]:
    paths = {}
    prefix_lower = normalize(DB_PREFIX)
    with open(DATABASE_FILE, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            raw = row.get("LocalArquivo", "").strip()
            if not raw:
                continue
            norm = normalize(raw)
            if norm.startswith(prefix_lower):
                rel = raw[len(DB_PREFIX):]
            else:
                rel = raw
            key = normalize(rel)
            if key not in paths:
                paths[key] = raw
    return paths


def write_detail_csv(filepath: Path, keys: set[str], backup: dict, server: dict, db: dict):
    with open(filepath, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["normalized_path", "original_path_backup", "original_path_server", "original_path_db"])
        for key in sorted(keys):
            writer.writerow([
                key,
                backup.get(key, ""),
                server.get(key, ""),
                db.get(key, ""),
            ])


def main():
    print("Loading backup files...")
    backup = load_backup()
    print(f"  {len(backup):,} unique paths")

    print("Loading server files...")
    server = load_server()
    print(f"  {len(server):,} unique paths")

    print("Loading database files...")
    db = load_database()
    print(f"  {len(db):,} unique paths")

    backup_keys = set(backup.keys())
    server_keys = set(server.keys())
    db_keys = set(db.keys())

    all_three = backup_keys & server_keys & db_keys
    backup_and_server_only = (backup_keys & server_keys) - db_keys
    backup_and_db_only = (backup_keys & db_keys) - server_keys
    server_and_db_only = (server_keys & db_keys) - backup_keys
    only_backup = backup_keys - server_keys - db_keys
    only_server = server_keys - backup_keys - db_keys
    only_db = db_keys - backup_keys - server_keys

    print("\n--- Intersection Report ---")
    print(f"  All three:            {len(all_three):>10,}")
    print(f"  Backup + Server only: {len(backup_and_server_only):>10,}")
    print(f"  Backup + DB only:     {len(backup_and_db_only):>10,}")
    print(f"  Server + DB only:     {len(server_and_db_only):>10,}")
    print(f"  Only Backup:          {len(only_backup):>10,}")
    print(f"  Only Server:          {len(only_server):>10,}")
    print(f"  Only DB:              {len(only_db):>10,}")

    OUTPUT_DIR.mkdir(exist_ok=True)

    print("\nWriting summary.csv...")
    with open(OUTPUT_DIR / "summary.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["region", "count"])
        writer.writerow(["all_three", len(all_three)])
        writer.writerow(["backup_and_server_only", len(backup_and_server_only)])
        writer.writerow(["backup_and_db_only", len(backup_and_db_only)])
        writer.writerow(["server_and_db_only", len(server_and_db_only)])
        writer.writerow(["only_backup", len(only_backup)])
        writer.writerow(["only_server", len(only_server)])
        writer.writerow(["only_db", len(only_db)])
        writer.writerow(["total_backup_unique", len(backup_keys)])
        writer.writerow(["total_server_unique", len(server_keys)])
        writer.writerow(["total_db_unique", len(db_keys)])

    regions = [
        ("all_three.csv", all_three),
        ("backup_and_server_only.csv", backup_and_server_only),
        ("backup_and_db_only.csv", backup_and_db_only),
        ("server_and_db_only.csv", server_and_db_only),
        ("only_backup.csv", only_backup),
        ("only_server.csv", only_server),
        ("only_db.csv", only_db),
    ]

    for filename, keys in regions:
        print(f"Writing {filename} ({len(keys):,} rows)...")
        write_detail_csv(OUTPUT_DIR / filename, keys, backup, server, db)

    print("\nDone. Output written to:", OUTPUT_DIR)


if __name__ == "__main__":
    main()

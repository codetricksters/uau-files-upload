import argparse
import base64
import fnmatch
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeRemainingColumn

from uau_api import UauAPI

console = Console()


def encode_file(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def collect_files(paths: list[str], include: list[str]) -> list[Path]:
    seen = set()
    result = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            console.print(f"[yellow]Warning:[/yellow] path not found, skipping: {raw}")
            continue
        candidates = p.rglob("*") if p.is_dir() else [p]
        for f in candidates:
            if not f.is_file():
                continue
            if include and not any(fnmatch.fnmatch(f.name, pat) for pat in include):
                continue
            resolved = f.resolve()
            if resolved not in seen:
                seen.add(resolved)
                result.append(resolved)
    return sorted(result)


def load_log(log_file: Path) -> dict:
    if log_file.exists():
        try:
            return json.loads(log_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {"uploads": {}}


def save_log(log_file: Path, log: dict, lock: threading.Lock) -> None:
    tmp = log_file.with_suffix(".tmp")
    with lock:
        tmp.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(log_file)


def make_uau(config: dict) -> UauAPI:
    uau = UauAPI(config["API_URL"], config["API_KEY"])
    uau.authenticate(config["LOGIN"], config["PASSWORD"])
    return uau


def upload_file(path: Path, args: argparse.Namespace, config: dict) -> dict:
    try:
        uau = make_uau(config)
        resp = uau.Anexo.anexar_arquivo(
            arquivo=encode_file(path),
            nome=path.name,
            caminho=args.server_file_path,
            identificador=args.server_file_id,
            usuario=config["LOGIN"],
        )
        if resp.ok:
            return {"path": path, "status": "success", "response_code": resp.status_code}
        else:
            return {
                "path": path,
                "status": "failed",
                "response_code": resp.status_code,
                "response_body": resp.text[:500],
            }
    except Exception as exc:
        return {"path": path, "status": "error", "error": str(exc)}


def parse_include(raw: list[str]) -> list[str]:
    patterns = []
    for item in raw:
        for part in item.replace(",", " ").split():
            patterns.append(part)
    return patterns


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Upload files to UAU server via Anexo API",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python files_upload.py upload/ --server-file-id 'PROCESSO 0-0' --server-file-path 'anexos/'\n"
            "  python files_upload.py upload/ --include '*.zip.*' --skip-uploaded --workers 4\n"
            "  python files_upload.py file.pdf another.pdf --server-file-id 'OBRA 1-100' --server-file-path 'docs/' --dry-run\n"
        ),
    )
    parser.add_argument("paths", nargs="+", help="Files or folders to upload")
    parser.add_argument("--server-file-id", required=True, metavar="ID", help='Server-side identifier, e.g. "PROCESSO 0-0"')
    parser.add_argument("--server-file-path", required=True, metavar="PATH", help='Server-side folder path, e.g. "anexos/"')
    parser.add_argument(
        "--include",
        nargs="+",
        default=[],
        metavar="PATTERN",
        help="Glob pattern(s) to filter filenames, e.g. '*.zip.*' '*.pdf'. Accepts all files if omitted.",
    )
    parser.add_argument("--skip-uploaded", action="store_true", help="Skip files already successfully uploaded (requires --log-file state)")
    parser.add_argument("--log-file", default="upload_log.json", metavar="FILE", help="JSON file used to track upload state (default: upload_log.json)")
    parser.add_argument("--workers", type=int, default=1, metavar="N", help="Number of concurrent uploads (default: 1)")
    parser.add_argument("--dry-run", action="store_true", help="List matched files without uploading")
    args = parser.parse_args()

    config = dotenv_values(".env")
    for key in ("API_URL", "API_KEY", "LOGIN", "PASSWORD"):
        if not config.get(key):
            console.print(f"[red]Error:[/red] missing .env key: {key}")
            sys.exit(1)

    include_patterns = parse_include(args.include)
    files = collect_files(args.paths, include_patterns)

    if not files:
        console.print("[yellow]No files matched.[/yellow]")
        sys.exit(0)

    log_file = Path(args.log_file)
    log = load_log(log_file)
    log_lock = threading.Lock()

    if args.dry_run:
        console.print(f"[bold]Dry run — {len(files)} file(s) matched:[/bold]")
        for f in files:
            console.print(f"  {f}")
        sys.exit(0)

    skipped, uploaded, failed = 0, 0, 0

    to_upload = []
    for f in files:
        key = str(f)
        if args.skip_uploaded and log["uploads"].get(key, {}).get("status") == "success":
            skipped += 1
        else:
            to_upload.append(f)

    if skipped:
        console.print(f"[dim]Skipping {skipped} already-uploaded file(s).[/dim]")

    if not to_upload:
        console.print("[green]Nothing to upload.[/green]")
        console.print(f"Summary: {skipped} skipped, 0 uploaded, 0 failed")
        sys.exit(0)

    workers = max(1, args.workers)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=False,
    ) as progress:
        task_id = progress.add_task("Uploading", total=len(to_upload))

        def run_upload(path: Path) -> dict:
            result = upload_file(path, args, config)
            key = str(path)
            entry = {
                "status": result["status"],
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "response_code": result.get("response_code"),
            }
            if "response_body" in result:
                entry["response_body"] = result["response_body"]
            if "error" in result:
                entry["error"] = result["error"]
            with log_lock:
                log["uploads"][key] = entry
            save_log(log_file, log, log_lock)
            progress.advance(task_id)
            return result

        if workers == 1:
            results = [run_upload(f) for f in to_upload]
        else:
            results = []
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {executor.submit(run_upload, f): f for f in to_upload}
                for future in as_completed(futures):
                    results.append(future.result())

    for r in results:
        if r["status"] == "success":
            uploaded += 1
        else:
            failed += 1
            label = f"HTTP {r.get('response_code', '?')}" if r["status"] == "failed" else r.get("error", "unknown error")
            console.print(f"[red]FAILED[/red] {r['path'].name}: {label}")

    status_color = "green" if failed == 0 else "red"
    console.print(
        f"[{status_color}]Summary:[/{status_color}] "
        f"{len(files)} matched | {skipped} skipped | {uploaded} uploaded | {failed} failed"
    )
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()

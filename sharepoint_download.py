"""Async download of SharePoint files via Microsoft Graph.

Two modes:
  * file    — download a single file given its SharePoint sharing/web URL.
  * library — download every file in a site library/folder to a local directory.

Auth is app-only (client-credentials) via azure-identity + msgraph-sdk, using
CLIENT_ID/CLIENT_SECRET/TENANT_ID from .env. The app registration must hold the
*application* Graph permissions Sites.Read.All (and/or Files.Read.All) with admin
consent, or requests fail with 403.

The Graph SDK resolves metadata (share links, sites, drive listings); file bytes
are streamed from each item's short-lived, pre-authenticated
`@microsoft.graph.downloadUrl` via aiohttp so downloads stay memory-bounded.
"""

import argparse
import asyncio
import base64
import sys
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from azure.identity.aio import ClientSecretCredential
from dotenv import dotenv_values
from kiota_abstractions.api_error import APIError
from msgraph import GraphServiceClient
from msgraph.generated.drives.item.items.item.children.children_request_builder import (
    ChildrenRequestBuilder,
)
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeRemainingColumn

console = Console()

SCOPES = ["https://graph.microsoft.com/.default"]
CHUNK_SIZE = 64 * 1024
# @microsoft.graph.downloadUrl is exposed by the SDK model as this additional-data key.
DOWNLOAD_URL_KEY = "@microsoft.graph.downloadUrl"


def encode_share_url(url: str) -> str:
    """Encode a sharing URL into the Graph shares token (u! + base64url, no padding)."""
    b64 = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii")
    return "u!" + b64.rstrip("=")


def make_client(config: dict) -> tuple[GraphServiceClient, ClientSecretCredential]:
    """Build an app-only GraphServiceClient. Caller must close the returned credential."""
    credential = ClientSecretCredential(
        tenant_id=config["TENANT_ID"],
        client_id=config["CLIENT_ID"],
        client_secret=config["CLIENT_SECRET"],
    )
    client = GraphServiceClient(credentials=credential, scopes=SCOPES)
    return client, credential


def _download_url(item) -> str | None:
    """Pull the pre-authenticated download URL from a DriveItem's additional data."""
    data = getattr(item, "additional_data", None) or {}
    return data.get(DOWNLOAD_URL_KEY)


async def resolve_shared_item(client: GraphServiceClient, share_url: str):
    """Resolve a SharePoint sharing/web URL to its driveItem (carries downloadUrl)."""
    token = encode_share_url(share_url)
    return await client.shares.by_shared_drive_item_id(token).drive_item.get()


async def resolve_site_drive_id(client: GraphServiceClient, site_url: str) -> str:
    """Resolve a site URL to the id of its default document library (drive)."""
    parts = urlsplit(site_url)
    hostname = parts.netloc
    site_path = parts.path.strip("/")
    # Graph site id form: {hostname}:/{server-relative-path}
    site_ref = f"{hostname}:/{site_path}" if site_path else hostname
    # Two-step: the colon-path form resolves the site but cannot be chained to
    # .drive directly — resolve to the canonical composite id first.
    site = await client.sites.by_site_id(site_ref).get()
    drive = await client.sites.by_site_id(site.id).drive.get()
    return drive.id


async def _list_children(client: GraphServiceClient, drive_id: str, item_id: str) -> list:
    """List all children of a drive item, following pagination."""
    query = ChildrenRequestBuilder.ChildrenRequestBuilderGetQueryParameters(
        select=["id", "name", "size", "folder", "file"],
    )
    config = ChildrenRequestBuilder.ChildrenRequestBuilderGetRequestConfiguration(query_parameters=query)
    builder = client.drives.by_drive_id(drive_id).items.by_drive_item_id(item_id).children
    page = await builder.get(request_configuration=config)

    items: list = []
    while page is not None:
        items.extend(page.value or [])
        next_link = page.odata_next_link
        if not next_link:
            break
        page = await builder.with_url(next_link).get()
    return items


async def collect_files(
    client: GraphServiceClient,
    drive_id: str,
    folder_id: str,
    recursive: bool,
    rel_prefix: str = "",
) -> list[tuple[str, object]]:
    """Return (relative_path, item) tuples for every file under a folder item."""
    results: list[tuple[str, object]] = []
    for item in await _list_children(client, drive_id, folder_id):
        rel = f"{rel_prefix}{item.name}"
        if item.folder is not None:
            if recursive:
                results.extend(
                    await collect_files(client, drive_id, item.id, recursive, rel + "/")
                )
        else:
            results.append((rel, item))
    return results


async def fetch_download_item(client: GraphServiceClient, drive_id: str, item_id: str):
    """Fetch a single drive item including its @microsoft.graph.downloadUrl."""
    return await client.drives.by_drive_id(drive_id).items.by_drive_item_id(item_id).get()


async def download_item(
    session: aiohttp.ClientSession,
    item,
    dest: Path,
    semaphore: asyncio.Semaphore,
) -> dict:
    """Stream a driveItem's content to dest atomically. Returns a result dict."""
    name = getattr(item, "name", None) or dest.name
    url = _download_url(item)
    if not url:
        return {"name": name, "status": "error", "error": "no download URL on item"}

    async with semaphore:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            async with session.get(url) as resp:
                if resp.status >= 400:
                    body = (await resp.text())[:400]
                    return {"name": name, "status": "failed", "error": f"HTTP {resp.status}: {body}"}
                with tmp.open("wb") as fh:
                    async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                        fh.write(chunk)
            tmp.replace(dest)
            size = dest.stat().st_size
            expected = getattr(item, "size", None)
            if expected is not None and size != expected:
                return {"name": name, "status": "failed", "error": f"size mismatch: got {size}, expected {expected}"}
            return {"name": name, "status": "success", "size": size}
        except Exception as exc:  # noqa: BLE001 — collect, don't abort the batch
            return {"name": name, "status": "error", "error": str(exc)}


def _progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
        console=console,
    )


async def run_file(config: dict, share_url: str, out: Path) -> int:
    client, credential = make_client(config)
    try:
        item = await resolve_shared_item(client, share_url)
        if getattr(item, "folder", None) is not None:
            console.print("[red]Error:[/red] the URL points to a folder, use the 'library' mode.")
            return 1
        async with aiohttp.ClientSession() as session:
            semaphore = asyncio.Semaphore(1)
            with _progress() as progress:
                task_id = progress.add_task(f"Downloading {getattr(item, 'name', out.name)}", total=1)
                result = await download_item(session, item, out, semaphore)
                progress.advance(task_id)
    finally:
        await credential.close()

    if result["status"] == "success":
        console.print(f"[green]Downloaded[/green] {out} ({result['size']:,} bytes)")
        return 0
    console.print(f"[red]FAILED[/red] {result['name']}: {result.get('error')}")
    return 1


async def run_library(
    config: dict, site_url: str, folder: str, out_dir: Path, recursive: bool, workers: int
) -> int:
    client, credential = make_client(config)
    try:
        drive_id = await resolve_site_drive_id(client, site_url)

        # Resolve the starting folder item id (root, or a nested path).
        if folder.strip("/"):
            path = folder.strip("/")
            start = await client.drives.by_drive_id(drive_id).items.by_drive_item_id(f"root:/{path}:").get()
        else:
            start = await client.drives.by_drive_id(drive_id).items.by_drive_item_id("root").get()

        console.print("Enumerating files...")
        files = await collect_files(client, drive_id, start.id, recursive)
        if not files:
            console.print("[yellow]No files found.[/yellow]")
            return 0
        console.print(f"[bold]{len(files)}[/bold] file(s) to download into {out_dir}")

        semaphore = asyncio.Semaphore(max(1, workers))
        async with aiohttp.ClientSession() as session:
            with _progress() as progress:
                task_id = progress.add_task("Downloading", total=len(files))

                async def worker(rel: str, item) -> dict:
                    # Re-fetch to obtain a fresh downloadUrl (list responses omit it).
                    full = await fetch_download_item(client, drive_id, item.id)
                    result = await download_item(session, full, out_dir / rel, semaphore)
                    progress.advance(task_id)
                    return result

                results = await asyncio.gather(*(worker(rel, item) for rel, item in files))
    finally:
        await credential.close()

    succeeded = sum(1 for r in results if r["status"] == "success")
    failed = [r for r in results if r["status"] != "success"]
    for r in failed:
        console.print(f"[red]FAILED[/red] {r['name']}: {r.get('error')}")
    color = "green" if not failed else "red"
    console.print(f"[{color}]Summary:[/{color}] {len(files)} matched | {succeeded} downloaded | {len(failed)} failed")
    return 0 if not failed else 1


def load_config() -> dict:
    config = dotenv_values(".env")
    missing = [k for k in ("TENANT_ID", "CLIENT_ID", "CLIENT_SECRET") if not config.get(k)]
    if missing:
        console.print(f"[red]Error:[/red] missing .env key(s): {', '.join(missing)}")
        sys.exit(1)
    return config


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download SharePoint files via Microsoft Graph (app-only auth).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            '  python sharepoint_download.py file "<sharepoint file url>" --out ./name.pdf\n'
            '  python sharepoint_download.py library "https://contoso.sharepoint.com/sites/Team" \\\n'
            '      --folder "Shared Documents/Sub" --out ./downloads --recursive --workers 8\n'
        ),
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    p_file = sub.add_parser("file", help="Download a single file by its SharePoint URL.")
    p_file.add_argument("url", help="SharePoint sharing or web URL of the file.")
    p_file.add_argument("--out", required=True, metavar="PATH", help="Local output file path.")

    p_lib = sub.add_parser("library", help="Download files from a site library/folder.")
    p_lib.add_argument("site_url", help="SharePoint site URL, e.g. https://host/sites/Team")
    p_lib.add_argument("--folder", default="", metavar="PATH", help="Folder path within the default library (default: root).")
    p_lib.add_argument("--out", required=True, metavar="DIR", help="Local output directory.")
    p_lib.add_argument("--recursive", action="store_true", help="Recurse into subfolders.")
    p_lib.add_argument("--workers", type=int, default=4, metavar="N", help="Concurrent downloads (default: 4).")

    args = parser.parse_args()
    config = load_config()

    try:
        if args.mode == "file":
            code = asyncio.run(run_file(config, args.url, Path(args.out)))
        else:
            code = asyncio.run(
                run_library(config, args.site_url, args.folder, Path(args.out), args.recursive, args.workers)
            )
    except APIError as exc:
        code = getattr(exc, "response_status_code", None)
        console.print(f"[red]Graph error:[/red] HTTP {code} — {getattr(exc, 'message', None) or exc}")
        if code == 403:
            console.print(
                "[yellow]hint:[/yellow] the app is likely missing the application permission "
                "Sites.Read.All / Files.Read.All (with admin consent)."
            )
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()

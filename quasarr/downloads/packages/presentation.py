"""One SABnzbd slot format for local records and every downloader."""

_MIB = 1024**2


def queue_slot(
    *,
    package_id,
    title,
    phase,
    category,
    total=None,
    loaded=0,
    eta=None,
    storage="",
    archive=False,
    kind="downloader",
    native_id=None,
    size_mb=None,
    index=0,
):
    # Protected releases have an estimated size but no reliable byte count.
    mb = size_mb if size_mb is not None else (total or 0) / _MIB
    remaining = max(0, (total or 0) - loaded) / _MIB if total else mb
    return {
        "index": index,
        "nzo_id": package_id or native_id,
        "priority": "Normal",
        "filename": f"[{phase}] {title}",
        "cat": category,
        "mbleft": int(float(remaining)) if remaining else 0,
        "mb": int(float(mb)) if mb else 0,
        "bytes": total or 0,
        "status": "Downloading",
        "percentage": min(100, loaded * 100 // total) if total else 0,
        # Radarr and Sonarr drop the whole queue over a value they cannot parse.
        "timeleft": eta or "23:59:59",
        "type": kind,
        "uuid": native_id,
        "is_archive": archive,
        "storage": storage,
    }


def history_slot(
    *,
    package_id,
    title,
    category,
    size,
    storage,
    failure="",
    archive=False,
    extraction="",
    kind="downloader",
    native_id=None,
):
    return {
        "fail_message": str(failure) if failure else "",
        "category": category,
        "storage": storage,
        "status": "Failed" if failure else "Completed",
        "nzo_id": package_id or native_id,
        "name": title,
        "bytes": int(size),
        "percentage": 100,
        "type": kind,
        "uuid": native_id,
        "is_archive": archive,
        "extraction_ok": extraction == "SUCCESSFUL",
        "extraction_status": extraction,
    }

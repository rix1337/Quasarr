"""One SABnzbd slot format for local records and every downloader."""

_MIB = 1024**2

_PHASE_EMOJI = {
    "CAPTCHA not solved!": "🔒",
    "Linkgrabber": "🔗",
    "Downloading": "⬇️",
    "Extracting": "📦",
    "Paused": "⏸️",
    "Queued": "⏳",
    "Checking links": "🔍",
    "Waiting to retry": "🔄",
    "Removal pending": "🗑️",
    "Awaiting Haul confirmation": "📨",
    "Awaiting pyLoad confirmation": "📨",
    "Haul unavailable": "🔌",
    "pyLoad unavailable": "🔌",
    "The Haul package could not be identified": "❓",
}
_LETTERS = {ord("A") + n: chr(0x1F170 + n) for n in range(26)}
# These four are also colored emoji. The invisible selector asks for plain text,
# or an iPhone shows them in red and blue next to the other letters.
_LETTERS |= {ord(c): _LETTERS[ord(c)] + "\ufe0e" for c in "ABOP"}
_DIGITS = {ord("1") + n: 0x2776 + n for n in range(9)}


def status_legend():
    """The labels of each status emoji, worded as on the package page."""
    legend = {}
    for phase, emoji in _PHASE_EMOJI.items():
        label = "CAPTCHA required" if phase == "CAPTCHA not solved!" else phase
        legend.setdefault(emoji, []).append(label)
    return legend


def source_emoji(key):
    """The key of a source as letter emoji, such as 🅰🅱 for "ab"."""
    return key.upper().translate(_LETTERS | _DIGITS)


def tagged_title(emoji, title):
    """Put emoji in front of a title for Radarr, Sonarr and Lidarr.

    They ignore emoji, but read a tag in brackets as the release group. Sonarr
    also drops a "The" that follows a word boundary, so its series would not be
    found. The invisible joiner directly before the title is no boundary.
    """
    return f"{emoji} \u200d{title}"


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
        "filename": tagged_title(_PHASE_EMOJI.get(phase, "⏳"), title),
        "name": title,
        "phase": phase,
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

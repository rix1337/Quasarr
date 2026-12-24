"""Addresses and folders of downloaders that run on their own server."""

import re
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4


def normalize_url(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if any(char.isspace() or ord(char) < 32 for char in value) or any(
        char in value for char in "?#\\"
    ):
        return ""
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return ""
    if (
        parts.scheme not in {"https", "http"}
        or not hostname
        or parts.username is not None
    ):
        return ""
    if port == 0 or parts.netloc.endswith(":"):
        return ""
    host = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None and (parts.scheme, port) not in {("http", 80), ("https", 443)}:
        host += f":{port}"
    segments = parts.path.strip("/").split("/")
    if (
        any(
            re.fullmatch(r"[A-Za-z0-9._~-]+", part) is None or part in {".", ".."}
            for part in segments
            if part
        )
        or "" in segments[1:]
    ):
        return ""
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


def normalize_root(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(char) < 32 for char in value)
    ):
        return ""
    value = value.strip()
    path = (
        PureWindowsPath(value)
        if re.match(r"^[A-Za-z]:|^\\\\", value)
        else PurePosixPath(value)
    )
    if not path.is_absolute() or ".." in path.parts:
        return ""
    return str(path)


def map_path(root, relative):
    path_type = (
        PureWindowsPath if re.match(r"^[A-Za-z]:|^\\\\", root) else PurePosixPath
    )
    return str(path_type(root).joinpath(*relative.split("/")))


def new_job_folder(prefix, title):
    """A folder no other job ever had, as a removal may have kept the files."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", title)[:72].strip("-_") or "release"
    return f"{prefix}{slug}--{uuid4().hex}"


def release_folder(title, taken):
    """`Quasarr/<title>`, with a number while something else uses that folder."""
    name = re.sub(r"[^a-zA-Z0-9._ ()\[\]-]+", "-", title)[:200].strip(" .-_")
    folder = f"Quasarr/{name or 'release'}"
    taken = {path.casefold() for path in taken}
    candidate, number = folder, 2
    while candidate.casefold() in taken:
        candidate, number = f"{folder}-{number}", number + 1
    return candidate


def is_release_folder(path):
    """Whether this is a folder directly in `Quasarr`. Nothing else is ever deleted."""
    parent, _, name = path.partition("/")
    return (
        parent == "Quasarr"
        and re.fullmatch(r"[a-zA-Z0-9._ ()\[\]-]+", name) is not None
        and name == name.strip(" .")
    )

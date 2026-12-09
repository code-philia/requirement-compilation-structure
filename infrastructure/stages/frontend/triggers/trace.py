"""Read bounded HTTP evidence from Playwright failure traces without request headers or payload values."""

import json
import re
from urllib.parse import parse_qsl, urlsplit
from zipfile import BadZipFile, ZipFile


def _object(data):
    try:
        value = json.loads(data)
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def failed_case_requests(path):
    """Keep application requests and safe error codes. Never publish headers or payload values."""
    entries = {}
    try:
        with ZipFile(path) as archive:
            for member in archive.infolist():
                if not member.filename.endswith(".network") or member.file_size > 24_000_000:
                    continue
                with archive.open(member) as stream:
                    for line in stream:
                        try:
                            snapshot = json.loads(line).get("snapshot", {})
                            request = snapshot.get("request", {})
                            response = snapshot.get("response", {})
                            url = urlsplit(request.get("url", ""))
                            if url.hostname not in {"localhost", "127.0.0.1", "::1"}:
                                continue
                            if not (url.path.startswith("/api/") or snapshot.get("_resourceType") in {"fetch", "xhr"}):
                                continue
                            entry = {"method": request.get("method"), "path": url.path, "status": response.get("status")}
                            if not isinstance(entry["method"], str) or not isinstance(entry["status"], int):
                                continue
                            entry["query_keys"] = sorted({name for name, _ in parse_qsl(url.query[:4096])})
                            body = request.get("postData", {}).get("text", "")
                            if isinstance(body, str) and body.startswith("{") and len(body) <= 8192:
                                entry["body_keys"] = sorted(_object(body))
                            sha = response.get("content", {}).get("_sha1")
                            if sha and entry["status"] >= 400:
                                try:
                                    resource = archive.getinfo("resources/" + sha)
                                except KeyError:
                                    pass
                                else:
                                    if resource.file_size <= 8192:
                                        data = _object(archive.read(resource))
                                        code = data.get("code") or data.get("error")
                                        if isinstance(code, str) and (code == "Unknown API route" or re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}", code)):
                                            entry["error"] = code
                        except (AttributeError, TypeError, ValueError, RecursionError):
                            continue
                        key = entry["method"], entry["path"], entry["status"]
                        entries[key] = entry
    except (OSError, BadZipFile, RuntimeError):
        return []
    # Failed requests first; include successful requests to distinguish an empty response
    # or a UI rendering error from a route that was never called.
    return sorted(entries.values(), key=lambda item: (item["status"] or 0) < 400)[:18]

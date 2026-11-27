"""Windows and Linux client downloads for active PeakDecline accounts."""
import json
import re
from pathlib import Path

from flask import Blueprint, abort, current_app, redirect, render_template, send_file, url_for
from flask_login import current_user

from .monitoring import is_monitoring_owner

downloads_bp = Blueprint("launcher_downloads", __name__, url_prefix="/launcher-preview")


@downloads_bp.before_request
def require_account():
    if not current_user.is_authenticated or not current_user.is_active:
        return redirect(url_for("auth.login", next="/launcher-preview/"))


@downloads_bp.after_request
def private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Accel-Buffering"] = "no"
    response.vary.add("Cookie")
    return response


def release(metadata_name="release.json"):
    root = Path(current_app.instance_path) / "launcher-downloads"
    try:
        metadata_path = root / metadata_name
        if not metadata_path.exists():
            return None
        data = json.loads(metadata_path.read_text())
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,100}\.(?:zip|exe|tar\.gz)", data["filename"]):
            return None
        if not re.fullmatch(r"[a-z0-9-]{1,80}", data["id"]):
            return None
        if not re.fullmatch(r"[a-f0-9]{64}", data["sha256"]):
            return None
        archive = root / data["filename"]
        if archive.is_symlink() or not archive.is_file() or archive.stat().st_size != data["bytes"]:
            return None
        if not isinstance(data["games"], list) or not data["games"]:
            return None
        data["size_label"] = (f'{data["bytes"] / 1_000_000_000:.2f} GB' if data["bytes"] >= 1_000_000_000
                              else f'{data["bytes"] / 1_000_000:.1f} MB')
        data["is_installer"] = data["filename"].endswith(".exe")
        data["is_installer_bundle"] = data.get("format") == "installer-bundle" and data["filename"].endswith(".zip")
        return data, archive
    except (OSError, ValueError, KeyError, TypeError):
        current_app.logger.warning("Private launcher release is unavailable")
        return None


@downloads_bp.get("/")
def index():
    available = release()
    linux = release("linux-release.json")
    return render_template("launcher_downloads.html", release=available[0] if available else None,
                           linux_release=linux[0] if linux else None)


@downloads_bp.get("/download/<release_id>")
def download(release_id):
    available = None
    for name in ("release.json", "linux-release.json", "update-controls.json"):
        candidate = release(name)
        if candidate is not None and candidate[0]["id"] == release_id:
            # The retired repair installer is not one of the public-facing client downloads.
            if name == "update-controls.json" and not is_monitoring_owner():
                abort(404)
            available = candidate
            break
    if available is None or available[0]["id"] != release_id:
        abort(404)
    metadata, archive = available
    media_type = "application/octet-stream" if metadata["is_installer"] else "application/zip"
    if metadata["filename"].endswith(".tar.gz"):
        media_type = "application/gzip"
    return send_file(archive, as_attachment=True, download_name=metadata["filename"],
                     mimetype=media_type, conditional=True, etag=metadata["sha256"], max_age=0)


def register(app):
    app.register_blueprint(downloads_bp)

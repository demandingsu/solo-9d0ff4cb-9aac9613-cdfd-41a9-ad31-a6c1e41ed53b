"""Flask application for the mural before/after affine comparison tool.

Routes
------
GET  /                     single-page application
GET  /healthz              liveness probe
POST /api/upload           multipart PNG upload (field name: image)
GET  /api/images/<id>      serve an uploaded PNG
POST /api/register         solve an affine from three landmark pairs
GET  /api/samples          list bundled sample images + landmark manifest
GET  /samples/<name>       serve bundled sample assets
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    jsonify,
    render_template,
    request,
    send_from_directory,
)

from .registration import read_png_size, register_payload

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATE_DIR = BASE_DIR / "templates"
SAMPLE_DIR = BASE_DIR / "samples"
DATA_DIR = Path(os.environ.get("MURAL_DATA_DIR", str(BASE_DIR / "data")))
UPLOAD_DIR = DATA_DIR / "uploads"

MAX_UPLOAD_BYTES = 64 * 1024 * 1024  # 64 MiB


def create_app(data_dir: Path | str | None = None) -> Flask:
    app = Flask(
        __name__,
        static_folder=str(STATIC_DIR),
        static_url_path="/static",
        template_folder=str(TEMPLATE_DIR),
    )
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    app.config["JSON_AS_ASCII"] = False

    upload_dir = Path(data_dir) / "uploads" if data_dir else UPLOAD_DIR
    upload_dir.mkdir(parents=True, exist_ok=True)
    app.config["MURAL_UPLOAD_DIR"] = upload_dir

    @app.get("/healthz")
    def healthz() -> Any:
        return jsonify({"ok": True, "service": "mural-compare"})

    @app.get("/")
    def index() -> Any:
        return render_template("index.html")

    @app.post("/api/upload")
    def upload() -> Any:
        f = request.files.get("image")
        if f is None or not f.filename:
            return jsonify({"ok": False, "error": "缺少 image 文件字段"}), 400
        if not f.filename.lower().endswith(".png") and f.mimetype != "image/png":
            return jsonify({"ok": False, "error": "仅支持 PNG 图片"}), 415

        data = f.read()
        if not data:
            return jsonify({"ok": False, "error": "上传文件为空"}), 400
        size = read_png_size(data)
        if size is None:
            return jsonify({"ok": False, "error": "文件不是有效的 PNG（或尺寸不受支持）"}), 400
        width, height = size

        image_id = uuid.uuid4().hex
        # Store raw bytes; id is unguessable and we always serve with png mimetype.
        (upload_dir / f"{image_id}.png").write_bytes(data)
        return jsonify(
            {
                "ok": True,
                "id": image_id,
                "name": f.filename,
                "width": width,
                "height": height,
                "url": f"/api/images/{image_id}",
            }
        ), 201

    @app.get("/api/images/<image_id>")
    def serve_image(image_id: str) -> Any:
        if not all(c in "0123456789abcdef" for c in image_id) or len(image_id) != 32:
            return jsonify({"ok": False, "error": "bad id"}), 400
        path = upload_dir / f"{image_id}.png"
        if not path.is_file():
            return jsonify({"ok": False, "error": "图片不存在或已过期"}), 404
        return send_from_directory(
            upload_dir, f"{image_id}.png", mimetype="image/png", max_age=3600
        )

    @app.post("/api/register")
    def register() -> Any:
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"ok": False, "reason": "bad_json", "message": "请求体必须是 JSON"}), 400
        pairs = payload.get("pairs") if isinstance(payload, dict) else None
        result = register_payload(pairs)
        return jsonify(result), 200 if result.get("ok") else 422

    @app.get("/api/samples")
    def list_samples() -> Any:
        manifest_path = SAMPLE_DIR / "manifest.json"
        manifest = {}
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                manifest = {}
        images = []
        for name in ("before.png", "after.png"):
            p = SAMPLE_DIR / name
            if p.is_file():
                size = read_png_size(p.read_bytes())
                images.append(
                    {
                        "slot": "a" if name == "before.png" else "b",
                        "name": name,
                        "url": f"/samples/{name}",
                        "width": size[0] if size else None,
                        "height": size[1] if size else None,
                    }
                )
        return jsonify({"ok": True, "images": images, "manifest": manifest})

    @app.get("/samples/<path:name>")
    def sample_file(name: str) -> Any:
        # Only allow the bundled sample filenames.
        if name not in ("before.png", "after.png", "manifest.json"):
            return jsonify({"ok": False, "error": "unknown sample"}), 404
        if not (SAMPLE_DIR / name).is_file():
            return jsonify({"ok": False, "error": "sample missing"}), 404
        mimetype = "application/json" if name.endswith(".json") else "image/png"
        return send_from_directory(SAMPLE_DIR, name, mimetype=mimetype)

    @app.errorhandler(413)
    def too_large(_err: Any) -> Any:
        return jsonify({"ok": False, "error": "图片超过 64 MiB 限制"}), 413

    return app


app = create_app()

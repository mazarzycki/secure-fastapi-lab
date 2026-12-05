import io

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

from app.advanced import uploads
from app.advanced.uploads import accept_image, safe_path


def png_bytes(size=(20, 20)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, format="PNG")
    return buf.getvalue()


def jpeg_with_gps() -> bytes:
    img, buf = Image.new("RGB", (20, 20), "blue"), io.BytesIO()
    exif = Image.Exif()
    exif[0x8825] = {2: (41.0, 24.0, 0.0)}             # GPSInfo: a latitude
    exif[0x010F] = "PhoneMaker"                      # camera make
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


@pytest.fixture
def client(tmp_path):
    app = FastAPI()

    @app.post("/upload", status_code=201)
    async def upload(file: UploadFile):
        return {"name": await accept_image(file, tmp_path)}

    return TestClient(app), tmp_path


def test_valid_png_is_stored_under_random_name(client):
    c, folder = client
    r = c.post("/upload", files={"file": ("../../etc/cron.d/evil.png", png_bytes(), "image/png")})
    assert r.status_code == 201
    name = r.json()["name"]
    assert name.endswith(".png") and "/" not in name and (folder / name).exists()


def test_html_disguised_as_image_is_rejected(client):
    c, _ = client
    r = c.post("/upload", files={"file": ("cat.png", b"<script>alert(1)</script>", "image/png")})
    assert r.status_code == 415


def test_oversized_and_huge_dimension_files(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(uploads, "MAX_BYTES", 1000)
    monkeypatch.setattr(uploads.read_limited, "__defaults__", (1000,))
    assert c.post("/upload", files={"file": ("a.png", png_bytes((300, 300)) + b"\0" * 2000, "image/png")}).status_code == 413
    monkeypatch.setattr(uploads.read_limited, "__defaults__", (5 * 1024 * 1024,))
    buf = io.BytesIO()
    Image.new("1", (6000, 6000)).save(buf, format="PNG")          # tiny file, 36 million pixels
    assert len(buf.getvalue()) < 100_000
    assert c.post("/upload", files={"file": ("bomb.png", buf.getvalue(), "image/png")}).status_code == 413


def test_metadata_and_appended_payload_are_removed(client):
    c, folder = client
    original = jpeg_with_gps() + b"<html><script>alert(1)</script></html>"   # a polyglot
    assert Image.open(io.BytesIO(original)).getexif()
    r = c.post("/upload", files={"file": ("me.jpg", original, "image/jpeg")})
    stored = (folder / r.json()["name"]).read_bytes()
    assert not Image.open(io.BytesIO(stored)).getexif()
    assert b"<script>" not in stored


def test_path_traversal_on_download(tmp_path):
    (tmp_path / "ok.png").write_bytes(b"x")
    assert safe_path(tmp_path, "ok.png").name == "ok.png"
    for evil in ("../secrets.env", "/etc/passwd", "..%2f..%2fetc/passwd", "sub/../../x"):
        with pytest.raises(Exception):
            safe_path(tmp_path, evil)

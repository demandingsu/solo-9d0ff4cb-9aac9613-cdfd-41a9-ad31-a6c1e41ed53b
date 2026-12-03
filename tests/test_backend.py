"""Backend tests: affine solver parity rules + Flask API smoke tests.

Run from the project root with the project venv:
    /tmp/venv/bin/python -m unittest tests.test_backend -v
(or any Python with Flask installed).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.registration import (  # noqa: E402
    RegistrationError,
    register_payload,
    solve_pairs_ba,
)
from app.server import create_app  # noqa: E402

MANIFEST = json.loads((ROOT / "samples" / "manifest.json").read_text(encoding="utf-8"))
A_LM = MANIFEST["slots"]["a"]["landmarks"]
B_LM = MANIFEST["slots"]["b"]["landmarks"]


def pairs_from_manifest():
    return [{"a": {"x": p["x"], "y": p["y"]}, "b": {"x": q["x"], "y": q["y"]}}
            for p, q in zip(A_LM, B_LM)]


class RegistrationMathTests(unittest.TestCase):
    def test_known_fixture_pairs_solve_and_residual(self):
        m = solve_pairs_ba(pairs_from_manifest())
        self.assertEqual(len(m), 6)
        self.assertGreater(abs(m[0] * m[4] - m[1] * m[3]), 1e-6)
        for p, q in zip(A_LM, B_LM):
            x = m[0] * q["x"] + m[1] * q["y"] + m[2]
            y = m[3] * q["x"] + m[4] * q["y"] + m[5]
            self.assertLess(abs(x - p["x"]), 1e-9)
            self.assertLess(abs(y - p["y"]), 1e-9)

    def test_collinear_source_rejected(self):
        pairs = [
            {"a": {"x": 1, "y": 2}, "b": {"x": 0, "y": 0}},
            {"a": {"x": 4, "y": 8}, "b": {"x": 100, "y": 0}},
            {"a": {"x": 7, "y": 14}, "b": {"x": 300, "y": 0}},
        ]
        with self.assertRaises(RegistrationError) as cm:
            solve_pairs_ba(pairs)
        self.assertEqual(cm.exception.reason, "collinear_source")

    def test_collinear_target_rejected(self):
        # Source B non-collinear; target A lies on y=0.
        pairs = [
            {"a": {"x": 0, "y": 0}, "b": {"x": 10, "y": 10}},
            {"a": {"x": 200, "y": 0}, "b": {"x": 200, "y": 20}},
            {"a": {"x": 400, "y": 0}, "b": {"x": 300, "y": 60}},
        ]
        with self.assertRaises(RegistrationError) as cm:
            solve_pairs_ba(pairs)
        self.assertEqual(cm.exception.reason, "collinear_target")

    def test_duplicate_point_rejected(self):
        pairs = pairs_from_manifest()
        pairs[2] = {"a": dict(pairs[0]["a"]), "b": dict(pairs[0]["b"])}
        with self.assertRaises(RegistrationError):
            solve_pairs_ba(pairs)

    def test_register_payload_shape(self):
        ok = register_payload(pairs_from_manifest())
        self.assertTrue(ok["ok"])
        self.assertEqual(len(ok["affine"]), 6)
        bad = register_payload([])
        self.assertFalse(bad["ok"])


class FlaskApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(data_dir=Path(self.tmp.name))
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_health_and_index(self):
        r = self.client.get("/healthz")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("壁画", r.get_data(as_text=True))

    def test_static_assets_served(self):
        for path in ("/static/js/affine.js", "/static/js/view.js",
                     "/static/js/app.js", "/static/css/app.css"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)

    def test_samples_list_and_files(self):
        r = self.client.get("/api/samples")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["ok"])
        slots = {im["slot"]: im for im in data["images"]}
        self.assertIn("a", slots)
        self.assertIn("b", slots)
        r = self.client.get(slots["a"]["url"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/png")
        self.assertEqual(r.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_upload_png_and_serve(self):
        png = (ROOT / "samples" / "before.png").read_bytes()
        r = self.client.post(
            "/api/upload",
            data={"image": (__import__("io").BytesIO(png), "before.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        meta = r.get_json()
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["width"], 960)
        self.assertEqual(meta["height"], 640)
        r2 = self.client.get(meta["url"])
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.data, png)

    def test_upload_rejects_non_png(self):
        r = self.client.post(
            "/api/upload",
            data={"image": (__import__("io").BytesIO(b"not a png"), "x.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 400)

    def test_register_endpoint_ok_and_bad(self):
        r = self.client.post("/api/register", json={"pairs": pairs_from_manifest()})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])

        bad = [
            {"a": {"x": 1, "y": 1}, "b": {"x": 0, "y": 0}},
            {"a": {"x": 2, "y": 2}, "b": {"x": 10, "y": 0}},
            {"a": {"x": 3, "y": 3}, "b": {"x": 20, "y": 0}},
        ]
        r = self.client.post("/api/register", json={"pairs": bad})
        self.assertEqual(r.status_code, 422)
        self.assertFalse(r.get_json()["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

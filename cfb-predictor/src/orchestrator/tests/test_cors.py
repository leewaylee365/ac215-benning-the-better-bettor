import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")

import app.main as main
from app import config

VERCEL = "https://the-better-bettor.vercel.app"
PREVIEW = "https://the-better-bettor-git-feat-x-team.vercel.app"
REGEX = r"https://the-better-bettor(-[a-z0-9-]+)?\.vercel\.app"


def client_with(origins: list[str], regex: str) -> TestClient:
    """A small app with the orchestrator's CORS settings, so the real app's import-time setup isn't needed."""
    with patch.object(config, "CORS_ORIGINS", origins), patch.object(config, "CORS_ORIGIN_REGEX", regex):
        options = main.cors_options()
    app = FastAPI()
    app.add_middleware(CORSMiddleware, **options)
    app.post("/predict")(lambda: {"ok": True})
    return TestClient(app)


def preflight(client: TestClient, origin: str):
    return client.options("/predict", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-access-code"})


class CorsTests(unittest.TestCase):
    def test_off_by_default(self):
        with patch.object(config, "CORS_ORIGINS", []), patch.object(config, "CORS_ORIGIN_REGEX", ""):
            self.assertIsNone(main.cors_options())

    def test_split_origins_accepts_spaces_and_commas(self):
        self.assertEqual(config.split_origins(" https://a.app, https://b.app  https://c.app,"),
                         ["https://a.app", "https://b.app", "https://c.app"])
        self.assertEqual(config.split_origins(""), [])

    def test_vercel_page_may_send_the_access_code(self):
        client = client_with([], REGEX)
        for origin in (VERCEL, PREVIEW):
            r = preflight(client, origin)
            self.assertEqual(r.status_code, 200, origin)
            self.assertEqual(r.headers["access-control-allow-origin"], origin)
            self.assertIn("x-access-code", r.headers["access-control-allow-headers"].lower())

    def test_other_sites_are_refused(self):
        client = client_with([VERCEL], REGEX)
        for origin in ("https://evil.example.com", "https://the-better-bettor.vercel.app.evil.com"):
            r = preflight(client, origin)
            self.assertEqual(r.status_code, 400, origin)
            self.assertNotIn("access-control-allow-origin", r.headers)

    def test_exact_origin_list(self):
        r = client_with(["https://bettor.example.com"], "").post(
            "/predict", headers={"Origin": "https://bettor.example.com"})
        self.assertEqual(r.headers["access-control-allow-origin"], "https://bettor.example.com")


if __name__ == "__main__":
    unittest.main()

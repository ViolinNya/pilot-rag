import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
import jwt
import numpy as np
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from pilot.config import ConnectorSettings, LEGACY_DIMENSIONS, Settings
from pilot.connector import METADATA_PATH
from pilot.retrieval import Piece
from pilot.store import Store
from pilot.web import create_app


ORIGIN = "https://pilot.example.test"
TOKEN = "fixture_" + "a" * 36
ISSUER = "https://identity.example.test/"
AUDIENCE = "pilot-test"


def vector(index):
    values = np.zeros(LEGACY_DIMENSIONS, dtype="<f4")
    values[index] = 1
    return values.tobytes()


class FixtureModel:
    def __init__(self, _model):
        pass

    async def close(self):
        pass

    async def embed(self, texts):
        return [vector(0 if "refund" in text.lower() else 1) for text in texts]


class ConnectorTests(unittest.IsolatedAsyncioTestCase):
    def setup_app(self, options):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = Settings(Path(temp.name), "local-fixture-password", ORIGIN, connector=options)
        store = Store(settings.data_dir / "pilot.sqlite3")
        store.initialize()
        uploads = [
            ("Handbook.md", "markdown", b"# Refunds"),
            ("Launch.pdf", "pdf", b"fixture PDF"),
        ]
        store.add_documents(uploads)
        first = store.claim_document()
        store.finish_document(first["id"], [Piece("Refunds", None, "Submit a refund within 14 days.")], [vector(0)])
        second = store.claim_document()
        store.finish_document(second["id"], [Piece("", 4, "The launch starts on Tuesday.")], [vector(1)])
        return create_app(settings, FixtureModel)

    def client(self, app, **headers):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN, headers=headers)

    async def test_disabled_connector_has_no_endpoint(self):
        app = self.setup_app(None)
        async with app.router.lifespan_context(app), self.client(app) as client:
            response = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(response.status_code, 404)

    async def test_bearer_search_and_fetch(self):
        app = self.setup_app(ConnectorSettings(bearer_token=TOKEN))
        async with app.router.lifespan_context(app), self.client(app) as client:
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            unauthorized = await client.post("/mcp", json=request)
            self.assertEqual(unauthorized.status_code, 401)
            self.assertEqual(unauthorized.headers.get("www-authenticate"), "Bearer")
            invalid = await client.post("/mcp", json=request, headers={"Authorization": "Bearer invalid"})
            self.assertEqual(invalid.status_code, 401)

            async with self.client(app, Authorization=f"Bearer {TOKEN}") as authenticated:
                async with streamable_http_client(f"{ORIGIN}/mcp", http_client=authenticated) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = (await session.list_tools()).tools
                        self.assertEqual({tool.name for tool in tools}, {"search", "fetch"})
                        self.assertTrue(all(tool.annotations.read_only_hint for tool in tools))
                        result = await session.call_tool("search", {"query": "What is the refund window?"})
                        self.assertFalse(result.is_error)
                        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
                        hit = result.structured_content["results"][0]
                        self.assertEqual(hit["title"], "Handbook.md — Refunds")
                        self.assertTrue(hit["url"].startswith(f"{ORIGIN}/source/"))
                        excerpt = await session.call_tool("fetch", {"id": hit["id"]})
                        self.assertEqual(excerpt.structured_content["text"], "Submit a refund within 14 days.")
                        self.assertEqual(excerpt.structured_content["metadata"]["section"], "Refunds")
                        missing = await session.call_tool("fetch", {"id": "0" * 32})
                        self.assertTrue(missing.is_error)
                        self.assertIn("This source is unavailable", missing.content[0].text)
                legacy = await authenticated.post(
                    "/mcp",
                    headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                        "name": "search", "arguments": {"query": "refund window"},
                    }},
                )
                self.assertEqual(legacy.status_code, 200)
                result = legacy.json()["result"]
                self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
            private = await client.get(hit["url"])
            self.assertEqual(private.status_code, 403)

    async def test_oauth_discovery_and_jwt_validation(self):
        app = self.setup_app(ConnectorSettings(
            oauth_issuer=ISSUER,
            oauth_jwks_url=f"{ISSUER}jwks",
            oauth_audience=AUDIENCE,
        ))
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        claims = {
            "iss": ISSUER, "aud": AUDIENCE, "sub": "pilot-user",
            "scope": "pilot:read", "exp": int(time.time()) + 600,
        }
        with patch("jwt.PyJWKClient.get_signing_key_from_jwt", return_value=SimpleNamespace(key=signing_key.public_key())):
            async with app.router.lifespan_context(app), self.client(app) as client:
                discovery = await client.get(METADATA_PATH)
                self.assertEqual(discovery.status_code, 200)
                self.assertEqual(discovery.json()["resource"], f"{ORIGIN}/mcp")
                self.assertEqual(discovery.json()["authorization_servers"], [ISSUER])
                query = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
                rejected = await client.post("/mcp", json=query)
                self.assertEqual(rejected.status_code, 401)
                self.assertIn(f"{ORIGIN}{METADATA_PATH}", rejected.headers["www-authenticate"])

                for overrides in (
                    {"iss": "https://other.example.test/"},
                    {"aud": "another-service"},
                    {"exp": 1},
                    {"scope": "another:scope"},
                ):
                    token = jwt.encode({**claims, **overrides}, signing_key, algorithm="RS256")
                    response = await client.post("/mcp", json=query, headers={"Authorization": f"Bearer {token}"})
                    self.assertIn(response.status_code, (401, 403), overrides)

                token = jwt.encode(claims, signing_key, algorithm="RS256")
                async with self.client(app, Authorization=f"Bearer {token}") as authenticated:
                    async with streamable_http_client(f"{ORIGIN}/mcp", http_client=authenticated) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            result = await session.call_tool("search", {"query": "When does the launch start?"})
                            hit = result.structured_content["results"][0]
                            excerpt = await session.call_tool("fetch", {"id": hit["id"]})
                            self.assertEqual(excerpt.structured_content["metadata"]["page"], 4)

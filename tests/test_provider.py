import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import numpy as np

from pilot.config import LEGACY_DIMENSIONS, LEGACY_EMBEDDING_PROFILE, ModelSettings
from pilot.provider import CompatibleProvider, ProviderError, check_connection
from pilot.retrieval import Piece, retrieve
from pilot.store import Store


def model_settings(**variables):
    with patch.dict(os.environ, variables, clear=True):
        return ModelSettings.from_env()


def example_index(directory):
    store = Store(Path(directory) / "pilot.sqlite3")
    store.initialize()
    store.add_documents([("Handbook.md", "markdown", b"# Refunds")])
    document = store.claim_document()
    vector = np.zeros(LEGACY_DIMENSIONS, dtype="<f4")
    vector[0] = 1
    store.finish_document(document["id"], [Piece("Refunds", None, "Refund within 14 days.")], [vector.tobytes()])
    return store, document["id"]


class CompatibleProviderTests(unittest.IsolatedAsyncioTestCase):
    def make_provider(self, settings, handler):
        provider = CompatibleProvider(settings, transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(provider.close)
        return provider

    async def test_split_providers_and_plain_text_citations(self):
        models = model_settings(
            OPENAI_BASE_URL="https://chat.test/api/v1/", OPENAI_API_KEY="chat-key", CHAT_MODEL="instruct",
            EMBEDDING_BASE_URL="http://embedding.test/v1", EMBEDDING_MODEL="local-embed",
        )

        def handler(request):
            payload = json.loads(request.content)
            if request.url.host == "embedding.test":
                self.assertEqual(request.url.path, "/v1/embeddings")
                self.assertNotIn("authorization", request.headers)
                self.assertEqual(payload, {"model": "local-embed", "input": ["first", "second"]})
                return httpx.Response(200, json={"data": [
                    {"index": 1, "embedding": [0, 3, 0]},
                    {"index": 0, "embedding": [2, 0, 0]},
                ]})
            self.assertEqual(str(request.url), "https://chat.test/api/v1/chat/completions")
            self.assertEqual(request.headers["authorization"], "Bearer chat-key")
            self.assertEqual(set(payload), {"model", "messages"})
            self.assertEqual(payload["model"], "instruct")
            context = json.loads(payload["messages"][1]["content"])
            self.assertEqual(context["excerpts"][0]["number"], 1)
            return httpx.Response(200, json={"choices": [{
                "finish_reason": "stop", "message": {"content": "Refund within 14 days [1]."},
            }]})

        provider = self.make_provider(models, handler)
        vectors = await provider.embed(["first", "second"])
        self.assertEqual([np.frombuffer(vector, dtype="<f4").tolist() for vector in vectors], [[1, 0, 0], [0, 1, 0]])
        answer = await provider.answer("How long?", [{"name": "Handbook", "content": "Refund within 14 days."}], "")
        self.assertEqual((answer.answer, answer.citations), ("Refund within 14 days.", [1]))

    async def test_query_size_mismatch_has_actionable_error(self):
        models = model_settings(OPENAI_BASE_URL="https://model.test/v1", EMBEDDING_MODEL="local-embed")
        provider = self.make_provider(models, lambda _: httpx.Response(200, json={
            "data": [{"embedding": [1, 0, 0]}],
        }))
        with TemporaryDirectory() as directory:
            store, _ = example_index(directory)
            with self.assertRaisesRegex(ProviderError, "EMBEDDING_INDEX_REVISION"):
                await retrieve(store, provider, "Refund deadline?", "")

    async def test_refusal_with_citations_remains_unanswered(self):
        model = model_settings(OPENAI_BASE_URL="https://model.test/v1")
        provider = self.make_provider(model, lambda _: httpx.Response(200, json={
            "choices": [{"message": {"content": "An unsupported claim. [1]\nNO_ANSWER"}}],
        }))
        reply = await provider.answer("When?", [{"name": "Handbook", "content": "No date given."}], "")
        self.assertEqual((reply.answer, reply.citations), ("", []))

    async def test_extractive_chat_returns_only_the_selected_source_text(self):
        model = model_settings(OPENAI_BASE_URL="https://model.test/v1", CHAT_EXTRACTIVE="1")

        def handler(request):
            payload = json.loads(request.content)
            schema = payload["response_format"]["json_schema"]["schema"]
            self.assertEqual(schema["properties"]["excerpt"]["enum"], [0, 1, 2])
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"excerpt":2}'}}]})

        provider = self.make_provider(model, handler)
        excerpts = [{"name": "Handbook", "content": "Ask for help by email."},
                    {"name": "Schedule", "content": "The pilot launches Tuesday at 16:30 UTC."}]
        result = await provider.answer("When does the pilot launch?", excerpts, "")
        self.assertEqual((result.answer, result.citations), (excerpts[1]["content"], [2]))

    async def test_connection_reports_chat_and_embeddings_independently(self):
        models = model_settings(OPENAI_BASE_URL="https://model.test/v1")

        def handler(request):
            if request.url.path.endswith("/chat/completions"):
                return httpx.Response(401, json={"error": "A private upstream error message"})
            return httpx.Response(200, json={"data": [{"embedding": [1, 0, 0]}]})

        result = await check_connection(self.make_provider(models, handler))
        self.assertFalse(result["chat"]["ok"])
        self.assertIn("API key", result["chat"]["message"])
        self.assertNotIn("A private upstream error message", result["chat"]["message"])
        self.assertTrue(result["embeddings"]["ok"])
        self.assertIn("3 dimensions", result["embeddings"]["message"])

    def test_default_and_separate_embedding_key(self):
        original = model_settings(OPENAI_API_KEY="chat-key")
        self.assertEqual(original.embedding_profile, LEGACY_EMBEDDING_PROFILE)
        self.assertEqual(original.embeddings.api_key, "chat-key")
        updated = model_settings(CHAT_MODEL="another-model", OPENAI_API_KEY="new-key", EMBEDDING_API_KEY="embed-key")
        self.assertEqual(updated.embedding_profile, original.embedding_profile)
        self.assertEqual(updated.embeddings.api_key, "embed-key")
        self.assertNotIn("embed-key", repr(updated))
    async def test_missing_openai_key_is_reported_without_requesting_openai(self):
        models = model_settings(OPENAI_BASE_URL="https://chat.test/v1", OPENAI_API_KEY="chat-key",
                                EMBEDDING_BASE_URL="https://api.openai.com/v1")
        provider = self.make_provider(models, lambda _: self.fail("No request should be sent to OpenAI."))
        with self.assertRaisesRegex(ProviderError, "EMBEDDING_API_KEY"):
            await provider.embed(["test text"])


class EmbeddingIndexTests(unittest.TestCase):
    def test_legacy_index_is_preserved_and_provider_change_requeues_uploads(self):
        with TemporaryDirectory() as directory:
            store, document_id = example_index(directory)
            _, token = store.add_invite(24, 10)
            store.initialize(LEGACY_EMBEDDING_PROFILE)
            with store.search_rows() as cursor:
                self.assertEqual(len(cursor.fetchall()), 1)

            updated = model_settings(OPENAI_BASE_URL="https://model.test/v1", EMBEDDING_MODEL="new-model")
            store.initialize(updated.embedding_profile)
            with store.search_rows() as cursor:
                self.assertEqual(cursor.fetchall(), [])
            document = store.claim_document()
            self.assertEqual((document["id"], document["payload"]), (document_id, b"# Refunds"))
            self.assertIsNotNone(store.invite(token))

            vector = np.array([1, 0, 0], dtype="<f4").tobytes()
            store.finish_document(document_id, [Piece("Refunds", None, "Refund within 14 days.")], [vector])
            store.initialize(updated.embedding_profile)
            self.assertEqual(store.documents()[0]["status"], "ready")

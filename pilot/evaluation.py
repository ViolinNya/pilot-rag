import json
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .demo import MARKDOWN_NAME, PDF_NAME, demo_documents
from .provider import CompatibleProvider
from .retrieval import SEARCH_COUNT, grounded_answer, identifiers, index_document, retrieve
from .store import Store


CATALOG = "Operations reference.md"
CATALOG_TEXT = b"""# CTL-401
The CTL-401 controller has a 24-month warranty.

# CTL-410
The CTL-410 controller has a 12-month warranty.

# E-104
For E-104, reseat the upstream cable before restarting the gateway.

# E-140
For E-140, clear the device cache before restarting the gateway.

# KIT-A17
The replacement filter for kit KIT-A17 is SKU FLT-203.

# KIT-A71
The replacement filter for kit KIT-A71 is SKU FLT-230.
"""


@dataclass(frozen=True)
class Source:
    file: str
    page: int | None = None
    section: str = ""

    @classmethod
    def from_record(cls, record):
        return cls(record["name"], record["page"], record["section"])

    def label(self):
        if self.page is not None:
            return f"{self.file}, page {self.page}"
        return f"{self.file}, {self.section}" if self.section else self.file


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    expected: Source | None = None
    facts: tuple[str, ...] = ()
    identifier: str = ""


CASES = (
    Case("pdf-launch", "What weekday and UTC time does the Atlas pilot launch?",
         Source(PDF_NAME, page=2), ("Tuesday", "16:30", "UTC")),
    Case("pdf-review", "How many minutes before the Atlas pilot launch does the review start?",
         Source(PDF_NAME, page=2), ("30",)),
    Case("markdown-support", "What email address handles Atlas pilot support requests?",
         Source(MARKDOWN_NAME, section="Atlas support handbook"), ("support@example.com",)),
    Case("sku-warranty", "What is the warranty term for CTL-401?",
         Source(CATALOG, section="CTL-401"), ("24",), "CTL-401"),
    Case("error-remedy", "What should I do before restarting the gateway for E-104?",
         Source(CATALOG, section="E-104"), ("upstream cable",), "E-104"),
    Case("kit-filter", "Which replacement filter SKU does KIT-A71 use?",
         Source(CATALOG, section="KIT-A71"), ("FLT-230",), "KIT-A71"),
    Case("unknown-price", "What is the annual price of the Atlas pilot in euros?"),
    Case("unknown-sku", "What is the warranty term for CTL-999?", identifier="CTL-999"),
)


def exact_matches(sources, identifier):
    return [source for source in sources if identifier in identifiers(source["content"])]


def rank(sources, expected):
    return next((position for position, source in enumerate(sources, 1) if Source.from_record(source) == expected), None)


async def evaluate(models):
    provider = CompatibleProvider(models)
    try:
        with TemporaryDirectory(prefix="pilot-rag-eval-") as directory:
            store = Store(Path(directory) / "evaluation.sqlite3")
            store.initialize(models.embedding_profile)
            store.add_documents([*demo_documents(), (CATALOG, "markdown", CATALOG_TEXT)])
            while document := store.claim_document():
                await index_document(store, provider, document)
            with store.search_rows() as cursor:
                ids = [row["id"] for row in cursor]
            corpus = list(store.sources(ids).values())
            return [await evaluate_case(store, provider, corpus, case) for case in CASES]
    finally:
        await provider.close()


async def evaluate_case(store, provider, corpus, case):
    retrieved = await retrieve(store, provider, case.question, "")
    semantic = await retrieve(store, provider, case.question, "", semantic_only=True) if case.identifier else retrieved
    answer, citations = await grounded_answer(store, provider, case.question, "", retrieved)
    shown = [Source.from_record(source).label() for source in citations]
    expected_label = case.expected.label() if case.expected else None
    facts_ok = bool(answer) and all(
        re.search(rf"(?<!\w){re.escape(fact)}(?!\w)", answer, re.IGNORECASE) for fact in case.facts
    )
    citations_ok = bool(shown) and all(label == expected_label for label in shown)
    exact = exact_matches(corpus, case.identifier) if case.identifier else []
    return {
        "case": case.name, "question": case.question, "identifier": case.identifier or None,
        "expected_source": expected_label, "expected_facts": case.facts,
        "semantic_rank": rank(semantic, case.expected), "retrieval_rank": rank(retrieved, case.expected),
        "exact_rank": rank(exact, case.expected), "exact_matches": len(exact) if case.identifier else None,
        "citations": shown, "answer": answer, "facts_ok": facts_ok, "citations_ok": citations_ok,
        "passed": (facts_ok and citations_ok) if case.expected else answer is None,
    }


def report(results, models, *, as_json):
    answerable = [result for result in results if result["expected_source"]]
    unknown = [result for result in results if not result["expected_source"]]
    exact_cases = [result for result in answerable if result["identifier"]]
    metrics = {
        "answerable": len(answerable),
        "semantic_hit_at_1": sum(result["semantic_rank"] == 1 for result in answerable),
        f"semantic_hit_at_{SEARCH_COUNT}": sum(result["semantic_rank"] is not None for result in answerable),
        "retrieval_hit_at_1": sum(result["retrieval_rank"] == 1 for result in answerable),
        f"retrieval_hit_at_{SEARCH_COUNT}": sum(result["retrieval_rank"] is not None for result in answerable),
        "correct_citations": sum(result["citations_ok"] for result in answerable),
        "answers_with_expected_facts": sum(result["facts_ok"] for result in answerable),
        "answers_with_correct_citations": sum(result["passed"] for result in answerable),
        "unanswerable": len(unknown),
        "correct_refusals": sum(result["passed"] for result in unknown),
        "identifier_cases": len(exact_cases),
        "identifier_semantic_hit_at_1": sum(result["semantic_rank"] == 1 for result in exact_cases),
        "identifier_exact_hit_at_1": sum(result["exact_rank"] == 1 for result in exact_cases),
    }
    profile = {
        "suite": "atlas-v1", "chat_model": models.chat.model, "embedding_model": models.embeddings.model,
        "embedding_dimensions": models.dimensions, "extractive_chat": models.extractive_chat,
    }
    if as_json:
        print(json.dumps({"profile": profile, "metrics": metrics, "cases": results}, ensure_ascii=True, indent=2))
    else:
        print(f"atlas-v1 | chat {models.chat.model} | embeddings {models.embeddings.model}")
        print(f"Semantic lookup: Hit@1 {metrics['semantic_hit_at_1']}/{len(answerable)}, "
              f"Hit@{SEARCH_COUNT} {metrics[f'semantic_hit_at_{SEARCH_COUNT}']}/{len(answerable)}")
        print(f"Chat retrieval: Hit@1 {metrics['retrieval_hit_at_1']}/{len(answerable)}, "
              f"Hit@{SEARCH_COUNT} {metrics[f'retrieval_hit_at_{SEARCH_COUNT}']}/{len(answerable)}")
        print(f"Answers with correct citations: {metrics['answers_with_correct_citations']}/{len(answerable)}")
        print(f"Correct sources: {metrics['correct_citations']}/{len(answerable)} | "
              f"Answers containing expected facts: {metrics['answers_with_expected_facts']}/{len(answerable)}")
        print(f"Correct refusals: {metrics['correct_refusals']}/{len(unknown)}")
        print(f"Identifier Hit@1: semantic {metrics['identifier_semantic_hit_at_1']}/{len(exact_cases)}, "
              f"exact {metrics['identifier_exact_hit_at_1']}/{len(exact_cases)}")
        for result in results:
            outcome = "PASS" if result["passed"] else "FAIL"
            print(f"{outcome} {result['case']} | semantic rank {result['semantic_rank'] or '-'} | "
                  f"chat rank {result['retrieval_rank'] or '-'} | exact rank {result['exact_rank'] or '-'} | "
                  f"expected {result['expected_source'] or 'no answer'}")
            if not result["passed"]:
                print(f"  Returned citations: {', '.join(result['citations']) or 'none'}")
    return 0 if all(result["passed"] for result in results) else 1

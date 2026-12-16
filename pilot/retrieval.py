import asyncio
import io
import logging
import re
from dataclasses import dataclass

import numpy as np
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from .provider import DIMENSION_MISMATCH, ProviderError
from .store import LimitError


log = logging.getLogger(__name__)
SEARCH_COUNT = 6
MAX_DOCUMENT_CHUNKS = 400
MAX_PDF_PAGES = 250
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$")
IDENTIFIER = re.compile(
    r"(?<![\w-])(?:[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+|0[xX][0-9A-Fa-f]+)(?![\w-])"
)
HYPHENS = str.maketrans("\u2010\u2011", "--")


class DocumentError(Exception):
    pass


@dataclass(frozen=True)
class Piece:
    section: str
    page: int | None
    text: str


def markdown_sections(text):
    heading, lines, fence = "", [], ""
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            if not fence:
                fence = marker
            elif marker == fence:
                fence = ""
        match = HEADING.match(line) if not fence else None
        if match:
            yield heading, None, "\n".join(lines)
            heading, lines = match.group(1).strip()[:160], [line]
        else:
            lines.append(line)
    yield heading, None, "\n".join(lines)


def pdf_sections(payload):
    try:
        reader = PdfReader(io.BytesIO(payload))
        if reader.is_encrypted:
            raise DocumentError("Upload an unlocked PDF.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise DocumentError(f"A PDF can contain up to {MAX_PDF_PAGES} pages.")
        for page_number, page in enumerate(reader.pages, start=1):
            yield "", page_number, page.extract_text() or ""
    except (PdfReadError, ValueError, OSError, TypeError, RecursionError):
        raise DocumentError("This PDF could not be read.") from None


def text_chunks(text, width=1500, overlap=160):
    text = text.strip().replace("\x00", "")
    while len(text) > width:
        boundary = max(text.rfind(mark, width // 2, width) for mark in ("\n\n", "\n", " "))
        boundary = boundary if boundary > 0 else width
        yield text[:boundary].strip()
        start = boundary - overlap
        word_boundary = text.find(" ", start, boundary)
        if word_boundary >= 0:
            start = word_boundary + 1
        text = text[start:].lstrip()
    if text:
        yield text


def extract_pieces(payload, kind):
    if kind == "pdf":
        sections = pdf_sections(payload)
    else:
        try:
            sections = markdown_sections(payload.decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise DocumentError("Save the Markdown file in UTF-8 and upload it again.") from None
    pieces = []
    for title, page, content in sections:
        for chunk in text_chunks(content):
            if len(pieces) >= MAX_DOCUMENT_CHUNKS:
                raise DocumentError("This document is too long. Split it into smaller files.")
            if any(character.isalnum() for character in chunk):
                pieces.append(Piece(title, page, chunk))
    if not pieces:
        raise DocumentError("No readable text was found. Use a PDF with a text layer or a Markdown file.")
    return pieces


def extract_page(payload, number):
    original = PdfReader(io.BytesIO(payload))
    page = original.pages[number - 1]
    writer = PdfWriter()
    writer.add_page(page, excluded_keys=["/AA", "/Annots"])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def index_document(store, provider, document):
    pieces = await asyncio.to_thread(extract_pieces, document["payload"], document["kind"])
    vectors = await provider.embed([piece.text for piece in pieces])
    store.finish_document(document["id"], pieces, vectors)


def resolve_citations(store, reply, sources):
    selected = list(dict.fromkeys(reply.citations))
    if not reply.answer.strip() or not selected or not all(1 <= i <= len(sources) for i in selected):
        return []
    ids = [sources[i - 1]["id"] for i in selected]
    current = store.sources(ids)
    return [current[chunk_id] for chunk_id in ids] if all(chunk_id in current for chunk_id in ids) else []


def identifiers(text):
    return {
        token.upper() for token in IDENTIFIER.findall(text.translate(HYPHENS))
        if any(character.isdigit() for character in token)
    }


async def grounded_answer(store, provider, question, previous_question, sources):
    if not sources:
        return None, []
    reply = await provider.answer(question, sources, previous_question)
    citations = resolve_citations(store, reply, sources)
    required = identifiers(question)
    if required:
        cited_identifiers = set().union(*(identifiers(row["content"]) for row in citations))
        if not (required | identifiers(reply.answer)) <= cited_identifiers:
            return None, []
    return (reply.answer if citations else None), citations


def exact_candidates(store, required):
    candidates = {}
    with store.chunk_texts() as rows:
        for row in rows:
            matched = required & identifiers(row["content"])
            if matched:
                candidates[row["id"]] = matched
    return candidates


def select_exact_ids(ranked, candidates, required):
    # Reserve the best-ranked evidence for each requested code before filling remaining slots.
    remaining = set(required)
    selected = set()
    for chunk_id in ranked:
        if remaining & candidates[chunk_id]:
            selected.add(chunk_id)
            remaining.difference_update(candidates[chunk_id])
        if not remaining:
            break
    if remaining or len(selected) > SEARCH_COUNT:
        return []
    for chunk_id in ranked:
        if len(selected) == SEARCH_COUNT:
            break
        selected.add(chunk_id)
    return [chunk_id for chunk_id in ranked if chunk_id in selected]


async def index_forever(store, provider, wake):
    while True:
        wake.clear()
        document = store.claim_document()
        if not document:
            await wake.wait()
            continue
        try:
            await index_document(store, provider, document)
        except (DocumentError, ProviderError, LimitError) as error:
            store.fail_document(document["id"], str(error))
        except Exception as error:
            log.error("Indexing failed for document %s (%s)", document["id"], type(error).__name__)
            store.fail_document(document["id"], "Indexing failed. Retry or upload another file.")


async def retrieve(store, provider, question, previous_question, *, semantic_only=False):
    if not store.has_indexed_chunks():
        return []
    required = set() if semantic_only else identifiers(question)
    candidates = None
    query = question if not previous_question else f"{previous_question}\n{question}"
    if required:
        candidates = await asyncio.to_thread(exact_candidates, store, required)
        found = set().union(*candidates.values())
        if not required <= found:
            return []
        if len(candidates) == 1:
            return list(store.sources(list(candidates)).values())
        query = question

    ranked = await semantic_ids(store, provider, query, candidates)
    ids = select_exact_ids(ranked, candidates, required) if candidates else ranked[:SEARCH_COUNT]
    sources = store.sources(ids)
    if required and not required <= set().union(*(identifiers(row["content"]) for row in sources.values())):
        return []
    return [sources[chunk_id] for chunk_id in ids if chunk_id in sources]


async def semantic_ids(store, provider, query, candidates):
    vector, = await provider.embed([query])
    query_vector = np.frombuffer(vector, dtype="<f4")
    matches = []
    with store.search_rows() as cursor:
        while rows := cursor.fetchmany(256):
            if candidates is not None:
                rows = [row for row in rows if row["id"] in candidates]
                if not rows:
                    continue
            if any(len(row["embedding"]) != len(vector) for row in rows):
                raise ProviderError(DIMENSION_MISMATCH)
            matrix = np.stack([np.frombuffer(row["embedding"], dtype="<f4") for row in rows])
            scores = matrix @ query_vector
            positions = np.argsort(-scores, kind="stable")
            if candidates is None:
                positions = positions[:SEARCH_COUNT]
            matches.extend((scores[position], rows[position]["id"]) for position in positions)

    matches.sort(key=lambda match: match[0], reverse=True)
    return [chunk_id for _, chunk_id in matches]

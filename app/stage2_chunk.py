"""Stage 2 - Data chunking.

The corpus mixes two very different shapes of data, so the chunking strategy
is chosen per document type instead of using one blind splitter:

* ``scheme_page``  -> one self-contained "scheme card" + one atomic chunk per
  headline fact + heading-aware chunks for narrative sections.
* ``amc_page``     -> one overview chunk, one chunk per editorial section and
  one compact scheme-list chunk (deliberately excluding return figures).
* ``help_faq``     -> the help article as a single FAQ chunk (split only when
  it exceeds the section limit).
* ``generic``      -> heading-aware sliding window.

Every chunk keeps its source URL, fetch date and scheme metadata so the
retrieval and generation stages can cite it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from app import config

log = logging.getLogger(__name__)


def now_stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def split_sentences(text: str) -> list[str]:
    protected = re.sub(r"(?<=\d)\.(?=\d)", "<DOT>", text)
    parts = re.split(r"(?<=[.!?])\s+", protected)
    return [part.replace("<DOT>", ".").strip() for part in parts if part.strip()]


def pack_sentences(sentences: list[str], max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for sentence in sentences:
        if size + len(sentence) + 1 > max_chars and current:
            chunks.append(" ".join(current))
            current = [sentence]
            size = len(sentence)
        else:
            current.append(sentence)
            size += len(sentence) + 1
    if current:
        chunks.append(" ".join(current))
    return chunks


def window(text: str, max_chars: int, overlap: int) -> list[str]:
    """Sentence-aware packing with a small sentence overlap.

    Splitting on sentence boundaries keeps chunks readable and avoids
    starting a chunk mid-word (important for citation snippets).
    """
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    sentences = split_sentences(text)
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for sentence in sentences:
        if current and size + len(sentence) + 1 > max_chars:
            chunks.append(" ".join(current))
            keep: list[str] = []
            keep_size = 0
            for previous in reversed(current):
                if keep_size + len(previous) + 1 > overlap:
                    break
                keep.insert(0, previous)
                keep_size += len(previous) + 1
            current = keep
            size = keep_size
        current.append(sentence)
        size += len(sentence) + 1
    if current:
        chunks.append(" ".join(current))
    return [chunk for chunk in chunks if chunk.strip()]


def make_id(*parts: Any) -> str:
    digest = hashlib.sha1("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()
    return digest[:16]


def base_chunk(document: dict[str, Any], chunk_type: str) -> dict[str, Any]:
    scheme = document.get("scheme") or {}
    return {
        "doc_id": document["doc_id"],
        "source_id": document["source_id"],
        "source_url": document["url"],
        "source_title": document["title"],
        "source_type": document["type"],
        "fetched_date": document["fetched_date"],
        "scheme_name": scheme.get("name"),
        "scheme_slug": scheme.get("search_id"),
        "category": scheme.get("sub_category") or scheme.get("category"),
        "chunk_type": chunk_type,
        "fact_key": None,
        "heading": None,
        "text": "",
        "char_count": 0,
    }


def scheme_chunks(document: dict[str, Any]) -> list[dict[str, Any]]:
    scheme = document["scheme"]
    facts = {fact["key"]: fact for fact in document["facts"]}
    name = scheme["name"]
    category = " ".join(filter(None, [scheme.get("sub_category"), scheme.get("category"), "fund"]))
    chunks: list[dict[str, Any]] = []

    # 1. Headline card: a single chunk that answers "tell me about this scheme".
    card_bits = [
        f"{name} is a {category} from {scheme.get('amc', 'HDFC Mutual Fund')}.",
        f"Expense ratio is {facts.get('expense_ratio', {}).get('value', 'not stated')}.",
        f"Exit load: {facts.get('exit_load', {}).get('value', 'not stated')}.",
        f"Minimum SIP is {facts.get('min_sip_investment', {}).get('value', 'not stated')}.",
        f"Minimum lumpsum investment is {facts.get('min_investment_amount', {}).get('value', 'not stated')}.",
        f"Lock-in: {facts.get('lock_in', {}).get('value', 'No lock-in')}.",
        f"Riskometer: {facts.get('riskometer', {}).get('value', 'not stated')}.",
        f"Benchmark: {facts.get('benchmark_name', {}).get('value', 'not stated')}.",
        f"AUM: {facts.get('aum', {}).get('value', 'not stated')}.",
    ]
    managers = facts.get("fund_manager", {}).get("value")
    if managers:
        card_bits.append(f"Fund manager: {managers}.")
    card = base_chunk(document, "scheme_card")
    card.update(
        {
            "chunk_id": make_id(document["doc_id"], "card"),
            "heading": "Scheme overview",
            "text": " ".join(card_bits),
            "char_count": len(" ".join(card_bits)),
        }
    )
    chunks.append(card)

    # 2. Atomic fact chunks. These are the backbone of precise factual answers.
    for fact in document["facts"]:
        value = str(fact["value"]).strip()
        label = fact["label"]
        if label == "Exit load":
            sentence = f"{name} exit load: {value}."
        elif label == "Expense ratio":
            sentence = f"{name} expense ratio (direct plan) is {value}."
        elif label == "Minimum SIP investment":
            sentence = f"{name} minimum SIP investment is {value}."
        elif label == "Minimum lumpsum investment":
            sentence = f"{name} minimum lumpsum investment is {value}."
        elif label == "Lock-in period":
            sentence = f"{name} lock-in period: {value}."
        elif label == "Riskometer":
            sentence = f"{name} riskometer level: {value}."
        elif label == "Benchmark":
            sentence = f"{name} benchmark is {value}."
        elif label == "Fund size (AUM)":
            sentence = f"{name} fund size (AUM) is {value}."
        elif label == "Fund manager":
            sentence = f"{name} is managed by {value}."
        elif label == "Registrar and transfer agent":
            sentence = f"{name} registrar and transfer agent is {value}."
        elif label == "NAV":
            nav_date = facts.get("nav_date", {}).get("value")
            suffix = f" as of {nav_date}" if nav_date else ""
            sentence = f"{name} NAV is {value}{suffix}."
        elif label == "Launch date":
            sentence = f"{name} was launched on {value}."
        elif label == "Stamp duty":
            sentence = f"{name} stamp duty on investment: {value}."
        elif label == "Portfolio turnover":
            sentence = f"{name} portfolio turnover is {value}."
        else:
            sentence = f"{name} {label.lower()}: {value}."

        text = f"{sentence} Source: {scheme.get('amc', 'HDFC Mutual Fund')} scheme page on Groww."
        chunk = base_chunk(document, "scheme_fact")
        chunk.update(
            {
                "chunk_id": make_id(document["doc_id"], "fact", fact["key"]),
                "fact_key": fact["key"],
                "heading": label,
                "text": text,
                "char_count": len(text),
            }
        )
        chunks.append(chunk)

    # 3. Narrative sections from the page (exit load details, tax, objective...).
    max_chars = int(config.get("chunking.section_max_chars", 700))
    overlap = int(config.get("chunking.section_overlap_chars", 120))
    for section in document["sections"]:
        pieces = window(section["text"], max_chars, overlap)
        for index, piece in enumerate(pieces):
            prefix = f"{name} - {section['heading']}: " if index == 0 else f"{name} - {section['heading']} (contd): "
            text = f"{prefix}{piece} Source: Groww scheme page."
            chunk = base_chunk(document, "scheme_section")
            chunk.update(
                {
                    "chunk_id": make_id(document["doc_id"], "section", section["heading"], index),
                    "heading": section["heading"],
                    "text": text,
                    "char_count": len(text),
                }
            )
            chunks.append(chunk)
    return chunks


def amc_chunks(document: dict[str, Any]) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    facts = {fact["key"]: fact["value"] for fact in document["facts"]}
    overview = [
        f"HDFC Mutual Fund is the mutual fund business of HDFC Asset Management Company.",
        f"Fund house: {facts.get('fund_house', 'HDFC Mutual Fund')}.",
        f"AMC incorporation date: {facts.get('amc_incorporation_date', 'not stated')}.",
        f"Sponsors: {facts.get('sponsor', 'not stated')}.",
        f"Trustee: {facts.get('trustee', 'not stated')}.",
        f"Managing Director: {facts.get('md', 'not stated')}.",
        f"Chief Investment Officer: {facts.get('cio', 'not stated')}.",
        f"Compliance officer: {facts.get('compliance_officer', 'not stated')}.",
        f"Investor service officer: {facts.get('investor_service_officer', 'not stated')}.",
        f"Registered address: {facts.get('registered_address', 'not stated')}.",
        f"Total AUM: {facts.get('total_aum', 'not stated')}.",
    ]
    text = " ".join(overview)
    chunk = base_chunk(document, "amc_overview")
    chunk.update(
        {
            "chunk_id": make_id(document["doc_id"], "overview"),
            "heading": "AMC overview",
            "text": text,
            "char_count": len(text),
        }
    )
    chunks.append(chunk)

    max_chars = int(config.get("chunking.section_max_chars", 700))
    overlap = int(config.get("chunking.section_overlap_chars", 120))
    for section in document["sections"]:
        for index, piece in enumerate(window(section["text"], max_chars, overlap)):
            prefix = f"HDFC Mutual Fund - {section['heading']}: "
            text = f"{prefix}{piece} Source: Groww AMC page."
            chunk = base_chunk(document, "amc_article")
            chunk.update(
                {
                    "chunk_id": make_id(document["doc_id"], "article", section["heading"], index),
                    "heading": section["heading"],
                    "text": text,
                    "char_count": len(text),
                }
            )
            chunks.append(chunk)

    tracked = {
        "hdfc-large-cap-fund-direct-growth",
        "hdfc-equity-fund-direct-growth",
        "hdfc-elss-tax-saver-fund-direct-plan-growth",
        "hdfc-mid-cap-fund-direct-growth",
    }
    for scheme in document.get("schemes", []):
        if scheme.get("search_id") not in tracked:
            continue
        text = (
            f"{scheme['name']} is listed on the HDFC Mutual Fund AMC page under "
            f"{scheme.get('sub_category') or scheme.get('category')}. "
            f"Expense ratio: {scheme.get('expense_ratio') or 'not stated'}%. "
            f"Exit load: {scheme.get('exit_load') or 'Nil'}. "
            f"Minimum SIP: INR {scheme.get('min_sip')}. "
            f"AUM: INR {scheme.get('aum_crore')} crore. "
            "Source: Groww AMC page."
        )
        chunk = base_chunk(document, "amc_scheme")
        chunk.update(
            {
                "chunk_id": make_id(document["doc_id"], "scheme", scheme["search_id"]),
                "scheme_name": scheme["name"],
                "scheme_slug": scheme["search_id"],
                "category": scheme.get("sub_category"),
                "heading": "Scheme on AMC page",
                "text": text,
                "char_count": len(text),
            }
        )
        chunks.append(chunk)
    return chunks


def faq_chunks(document: dict[str, Any]) -> list[dict[str, Any]]:
    max_chars = int(config.get("chunking.section_max_chars", 700))
    chunks: list[dict[str, Any]] = []
    for section in document["sections"]:
        text = f"{section['heading']}: {section['text']}"
        for index, piece in enumerate(window(text, max_chars, 80)):
            chunk = base_chunk(document, "help_faq")
            chunk.update(
                {
                    "chunk_id": make_id(document["doc_id"], "faq", index),
                    "heading": section["heading"],
                    "text": piece,
                    "char_count": len(piece),
                }
            )
            chunks.append(chunk)
    return chunks


def generic_chunks(document: dict[str, Any]) -> list[dict[str, Any]]:
    max_chars = int(config.get("chunking.section_max_chars", 700))
    overlap = int(config.get("chunking.section_overlap_chars", 120))
    chunks: list[dict[str, Any]] = []
    for section in document["sections"]:
        body = section["text"]
        if document["doc_id"] == "sebi-riskometer":
            body = (
                "SEBI riskometer: mutual fund schemes are labelled with a risk level. "
                "The levels are Low, Moderate, Moderately High, High and Very High. "
                "The riskometer indicates the risk of the scheme and is reviewed periodically. "
                + body
            )
        for index, piece in enumerate(window(body, max_chars, overlap)):
            prefix = f"{document['title']} - {section['heading']}: "
            text = f"{prefix}{piece}"
            chunk = base_chunk(document, "reference")
            chunk.update(
                {
                    "chunk_id": make_id(document["doc_id"], "ref", index),
                    "heading": section["heading"],
                    "text": text,
                    "char_count": len(text),
                }
            )
            chunks.append(chunk)
    return chunks


def blog_chunks(document: dict[str, Any]) -> list[dict[str, Any]]:
    max_chars = int(config.get("chunking.section_max_chars", 700))
    overlap = int(config.get("chunking.section_overlap_chars", 120))
    chunks: list[dict[str, Any]] = []
    for section in document["sections"]:
        for index, piece in enumerate(window(section["text"], max_chars, overlap)):
            prefix = f"Groww guide - {section['heading']}: "
            text = f"{prefix}{piece}"
            chunk = base_chunk(document, "blog_section")
            chunk.update(
                {
                    "chunk_id": make_id(document["doc_id"], "blog", section["heading"], index),
                    "heading": section["heading"],
                    "text": text,
                    "char_count": len(text),
                }
            )
            chunks.append(chunk)
    return chunks


BUILDERS = {
    "scheme_page": scheme_chunks,
    "amc_page": amc_chunks,
    "help_faq": faq_chunks,
    "blog_article": blog_chunks,
    "generic": generic_chunks,
}


def run() -> dict[str, Any]:
    raw_dir = config.data_dir() / "raw"
    index_path = raw_dir / "index.json"
    if not index_path.exists():
        raise FileNotFoundError("Run stage 1 first: no data/raw/index.json")
    index = json.loads(index_path.read_text(encoding="utf-8"))

    all_chunks: list[dict[str, Any]] = []
    for entry in index["documents"]:
        document = json.loads((config.ROOT / entry["file"]).read_text(encoding="utf-8"))
        chunks = BUILDERS[document["type"]](document)
        for order, chunk in enumerate(chunks):
            chunk["order"] = order
            chunk["chunk_index"] = len(all_chunks)
            chunk["embedding_model"] = config.get("embedding.model")
            all_chunks.append(chunk)
        log.info("%s -> %d chunks", document["doc_id"], len(chunks))

    # Drop near-duplicates while preserving order.
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for chunk in all_chunks:
        fingerprint = re.sub(r"\s+", " ", chunk["text"].lower())[:220]
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        unique.append(chunk)

    output_dir = config.ensure_dir("chunks")
    (output_dir / "chunks.json").write_text(
        json.dumps(unique, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    by_type: dict[str, int] = {}
    by_doc: dict[str, int] = {}
    for chunk in unique:
        by_type[chunk["chunk_type"]] = by_type.get(chunk["chunk_type"], 0) + 1
        by_doc[chunk["doc_id"]] = by_doc.get(chunk["doc_id"], 0) + 1

    summary = {
        "stage": "2_chunking",
        "created_at": now_stamp(),
        "total_chunks": len(unique),
        "by_type": by_type,
        "by_document": by_doc,
        "avg_chars": round(sum(c["char_count"] for c in unique) / max(len(unique), 1)),
        "strategy": {
            "scheme_page": "scheme card + atomic fact chunks + heading-aware sections",
            "amc_page": "AMC overview + editorial sections + tracked scheme list",
            "help_faq": "FAQ article chunks",
            "generic": "heading-aware sliding window",
        },
        "config": config.get("chunking"),
        "file": "data/chunks/chunks.json",
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    print(json.dumps(run(), indent=2))

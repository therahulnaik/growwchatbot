"""Stage 5 - Citation-safe answer generation.

Flow: deterministic guardrails -> retrieval -> Groq completion (or extractive
fallback) -> sentence limiting -> citation + "last updated" metadata.
Every request is logged with the prompt, retrieved chunks and raw output so
the demo can expose the full pipeline.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from app import config
from app.stage2_chunk import split_sentences
from app.stage4_retrieve import search

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the Groww MF Facts Assistant, a facts-only FAQ bot for HDFC Mutual Fund schemes listed on Groww.
Answer strictly from the provided CONTEXT.
Rules:
- Facts only. Never give investment advice, opinions, recommendations, predictions or return comparisons.
- Use at most 3 short sentences. No preamble such as "Based on the context".
- Quote figures and scheme names exactly as they appear in the context.
- If the context does not contain the answer, reply with exactly: NOT_IN_CONTEXT
- Never ask for or repeat personal data such as PAN, Aadhaar, account numbers, OTPs, emails or phone numbers.
- Do not add links or a source line; the application adds the citation."""


def corpus_date() -> str:
    path = config.data_dir() / "raw" / "index.json"
    if path.exists():
        index = json.loads(path.read_text(encoding="utf-8"))
        dates = [doc.get("fetched_date") for doc in index.get("documents", []) if doc.get("fetched_date")]
        if dates:
            parsed = []
            for value in dates:
                try:
                    parsed.append(datetime.strptime(value, "%d %b %Y"))
                except ValueError:
                    continue
            if parsed:
                return max(parsed).strftime("%d %b %Y")
    return datetime.now(timezone.utc).strftime("%d %b %Y")


def classify(question: str) -> dict[str, Any]:
    text = question.lower()
    patterns = config.get("guardrails.pii_patterns", {})
    hits = []
    for name, pattern in patterns.items():
        if re.search(pattern, question, re.I):
            hits.append(name)
    if re.search(r"\botp\b|one[- ]time password", text):
        hits.append("otp")
    if hits:
        return {"decision": "refuse", "category": "pii", "matched": sorted(set(hits))}

    for keyword in config.get("guardrails.advisory_keywords", []):
        if keyword in text:
            return {"decision": "refuse", "category": "advisory", "matched": keyword}

    for keyword in config.get("guardrails.performance_keywords", []):
        if keyword in text:
            return {"decision": "refuse", "category": "performance", "matched": keyword}

    return {"decision": "allow", "category": "factual", "matched": None}


def other_amc_mention(question: str) -> str | None:
    """Return a non-HDFC fund house named in the question, if any."""
    text = question.lower()
    for keyword in config.get("guardrails.other_amc_keywords", []):
        if re.search(rf"\b{re.escape(keyword)}\b", text):
            return keyword
    return None


def strip_noise(text: str) -> str:
    text = re.sub(r"(?is) thinking.*? response", "", text)
    text = re.sub(r"\[S\d+\]", "", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"(?i)\bsource\s*:.*$", "", text)
    text = re.sub(r"(?i)^\s*(answer|response)\s*:\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def limit_sentences(text: str, limit: int) -> str:
    sentences = split_sentences(text)
    text = " ".join(sentences[:limit]).strip()
    if text and text[-1] not in ".!?":
        text += "."
    return text


def build_prompt(question: str, results: list[dict[str, Any]]) -> str:
    blocks = []
    for index, result in enumerate(results[:4], start=1):
        scheme = result.get("scheme_name") or "HDFC Mutual Fund"
        blocks.append(
            f"[S{index}] ({scheme} | {result.get('chunk_type')}) {result.get('text')}\n"
            f"Source: {result.get('source_url')} (retrieved {result.get('fetched_date')})"
        )
    context = "\n\n".join(blocks)
    return f"QUESTION:\n{question}\n\nCONTEXT:\n{context}\n\nAnswer now."


def extractive_answer(
    results: list[dict[str, Any]],
    fact: str | None,
    scheme: str | None = None,
    amc_scope: bool = False,
    question: str = "",
) -> str:
    if not results:
        return ""
    # An AMC question is about the fund house as a whole, so the top
    # amc_overview chunk wins over a scheme-level fact of the same key.
    chosen = results[0]
    if fact and not amc_scope:
        candidates = [result for result in results if result.get("fact_key") == fact]
        if scheme:
            candidates = [
                result for result in candidates if result.get("scheme_slug") == scheme
            ] or candidates
        if candidates:
            chosen = candidates[0]
    text = re.sub(r"(?i)\s*source\s*:.*$", "", chosen.get("text", "")).strip()
    text = re.sub(r"\.{2,}", ".", text)
    sentences = [sentence for sentence in split_sentences(text) if sentence.strip()]

    # Long chunks (AMC overview, help articles) may keep the asked fact in a
    # later sentence. Pick the sentence that best matches the question.
    if question and len(sentences) > 1:
        stopwords = {
            "what", "which", "who", "how", "is", "the", "of", "for", "a", "an",
            "and", "to", "in", "on", "do", "i", "my", "can", "you", "me",
            "please", "tell", "about", "does", "are", "was", "it", "this",
            "that", "with", "from", "at", "as", "be", "will", "should", "give",
            "any", "there", "hdfc", "fund", "scheme", "mutual", "direct",
            "plan", "growth",
        }
        terms = {
            term for term in re.findall(r"[a-z0-9]+", question.lower())
            if len(term) > 2 and term not in stopwords
        }
        best_sentence = ""
        best_overlap = 0
        if terms:
            for sentence in sentences:
                sentence_terms = set(re.findall(r"[a-z0-9]+", sentence.lower()))
                overlap = len(terms & sentence_terms)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_sentence = sentence
        if best_sentence:
            return limit_sentences(best_sentence, 2)

    return limit_sentences(" ".join(sentences[:2]), 2)


def call_llm(prompt: str) -> tuple[str | None, dict[str, Any], str | None]:
    api_key = config.env(str(config.get("llm.api_key_env")))
    if not config.has_env(str(config.get("llm.api_key_env"))):
        return None, {}, "GROQ_API_KEY is not set or is still the placeholder from .env.example"
    model = config.env(str(config.get("llm.model_env")), str(config.get("llm.model")))
    started = time.perf_counter()
    try:
        from groq import Groq

        client = Groq(api_key=api_key)
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=float(config.get("llm.temperature", 0.1)),
            max_tokens=int(config.get("llm.max_tokens", 400)),
        )
        raw = (response.choices[0].message.content or "").strip()
        usage = {}
        if getattr(response, "usage", None):
            usage = {
                "prompt_tokens": getattr(response.usage, "prompt_tokens", None),
                "completion_tokens": getattr(response.usage, "completion_tokens", None),
                "total_tokens": getattr(response.usage, "total_tokens", None),
            }
        return raw, {**usage, "model": model, "latency_ms": round((time.perf_counter() - started) * 1000, 1)}, None
    except Exception as exc:  # noqa: BLE001 - fall back to extractive answer
        return None, {"model": model, "latency_ms": round((time.perf_counter() - started) * 1000, 1)}, str(exc)


def refusal(question: str, guard: dict[str, Any], retrieval: dict[str, Any] | None) -> dict[str, Any]:
    category = guard["category"]
    if category == "pii":
        text = (
            "I cannot accept or store personal information such as PAN, Aadhaar, account numbers, OTPs, emails or phone numbers. "
            "Please ask a general, factual question about the HDFC schemes covered here."
        )
        link = config.get("guardrails.educational_link")
        link_title = "Groww - HDFC Mutual Fund schemes"
    elif category == "advisory":
        text = (
            "I cannot advise on buying, selling, holding or switching schemes. "
            "I can share factual details such as expense ratio, exit load, minimum SIP, lock-in and benchmark for the HDFC schemes covered here."
        )
        link = config.get("guardrails.educational_link")
        link_title = "Groww - HDFC Mutual Fund schemes"
    elif category == "performance":
        text = (
            "I cannot compute, compare or comment on returns or performance. "
            "For official performance information, please refer to the HDFC Mutual Fund factsheet."
        )
        link = config.get("guardrails.factsheet_link")
        link_title = "HDFC Mutual Fund factsheet"
    else:
        text = (
            "I can only answer factual questions about the HDFC schemes covered here: Large Cap, Flexi Cap, ELSS Tax Saver and Mid Cap. "
            "Try asking about expense ratio, exit load, minimum SIP, lock-in, riskometer or statement downloads."
        )
        link = config.get("guardrails.educational_link")
        link_title = "Groww - HDFC Mutual Fund schemes"

    return {
        "question": "[redacted: personal data detected]" if category == "pii" else question,
        "guardrail": guard,
        "answer": {
            "text": limit_sentences(text, int(config.get("guardrails.max_answer_sentences", 3))),
            "mode": "guardrail",
            "sentences": len(split_sentences(text)),
            "citations": [{"url": link, "title": link_title, "primary": True, "type": "educational"}],
            "primary_source": {"url": link, "title": link_title},
            "last_updated": corpus_date(),
        },
        "retrieval": retrieval,
        "generation": {"prompt": None, "raw_response": None, "model": None, "error": None},
    }


def answer_question(question: str, top_k: int | None = None, persist_log: bool = True) -> dict[str, Any]:
    """Public entry point. Never let an unexpected runtime error become a bare 500."""
    question = (question or "").strip()
    if not question:
        raise ValueError("Question is empty")
    try:
        return _answer_question(question, top_k=top_k, persist_log=persist_log)
    except Exception as exc:  # noqa: BLE001 - keep the API usable on runtime errors
        log.exception("Unexpected answer failure")
        try:
            guard = {"decision": "refuse", "category": "unavailable", "matched": str(exc)}
            payload = refusal(question, guard, None)
            payload["answer"]["text"] = (
                "I could not complete the answer right now. Please try again."
            )
            payload["generation"]["error"] = str(exc)
            return finalize(payload, persist_log=False)
        except Exception:  # noqa: BLE001 - final safety net
            log.exception("Could not build the fallback response")
            return {
                "question": question,
                "guardrail": {"decision": "refuse", "category": "unavailable", "matched": None},
                "answer": {
                    "text": "I could not complete the answer right now. Please try again.",
                    "mode": "guardrail",
                    "sentences": 1,
                    "citations": [
                        {
                            "url": str(config.get("guardrails.educational_link")),
                            "title": "Groww - HDFC Mutual Fund schemes",
                            "primary": True,
                            "type": "educational",
                        }
                    ],
                    "primary_source": {
                        "url": str(config.get("guardrails.educational_link")),
                        "title": "Groww - HDFC Mutual Fund schemes",
                    },
                    "last_updated": corpus_date(),
                },
                "retrieval": None,
                "generation": {"prompt": None, "raw_response": None, "model": None, "error": None},
            }


def _answer_question(question: str, top_k: int | None = None, persist_log: bool = True) -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise ValueError("Question is empty")

    guard = classify(question)
    retrieval: dict[str, Any] | None = None

    if guard["decision"] == "refuse" and guard["category"] == "pii":
        payload = refusal(question, guard, retrieval)
        return finalize(payload, persist_log)

    try:
        retrieval = search(question, top_k=top_k)
    except Exception as exc:  # noqa: BLE001
        log.exception("Retrieval failed")
        fallback_guard = {"decision": "refuse", "category": "unavailable", "matched": str(exc)}
        payload = refusal(question, fallback_guard, retrieval)
        payload["answer"]["text"] = "The knowledge base is not built yet, so I cannot answer factual questions right now."
        payload["generation"]["error"] = str(exc)
        return finalize(payload, persist_log)

    if guard["decision"] == "refuse":
        return finalize(refusal(question, guard, retrieval), persist_log)

    other_amc = other_amc_mention(question)
    if other_amc:
        out_of_scope = {
            "decision": "refuse",
            "category": "out_of_scope",
            "matched": f"other_amc:{other_amc}",
        }
        return finalize(refusal(question, out_of_scope, retrieval), persist_log)

    if retrieval["best_score"] < retrieval["threshold"]:
        out_of_scope = {"decision": "refuse", "category": "out_of_scope", "matched": retrieval["best_score"]}
        return finalize(refusal(question, out_of_scope, retrieval), persist_log)

    results = retrieval["results"]
    prompt = build_prompt(question, results)
    raw, meta, error = call_llm(prompt)
    mode = "llm"
    text = strip_noise(raw or "")

    if not text or text.upper().startswith("NOT_IN_CONTEXT"):
        hints = retrieval["hints"]
        text = extractive_answer(
            results,
            hints.get("fact"),
            hints.get("scheme"),
            bool(hints.get("amc_scope")),
            question,
        )
        mode = "extractive"
        if error is None:
            error = "LLM returned NOT_IN_CONTEXT" if raw else "Empty LLM response"

    text = limit_sentences(text, int(config.get("guardrails.max_answer_sentences", 3)))

    # Pick the citation whose chunk overlaps the generated answer most. This
    # keeps the link aligned with the facts actually stated, even when the LLM
    # blended several retrieved chunks.
    def terms(value: str) -> set[str]:
        stopwords = {
            "the", "and", "for", "with", "from", "that", "this", "are", "was",
            "has", "have", "its", "fund", "scheme", "hdfc", "direct", "plan",
            "growth", "mutual", "is", "of", "a", "an", "to", "in", "on", "by",
            "as", "at", "or", "be", "it", "can", "you", "your",
        }
        return {
            term for term in re.findall(r"[a-z0-9]+", value.lower())
            if len(term) > 2 and term not in stopwords
        }

    answer_terms = terms(text)
    hints = retrieval["hints"]

    def citation_rank(result: dict[str, Any]) -> tuple[float, int, int, int, int]:
        """Overlap first, then prefer the hinted scheme page and fact."""
        overlap = len(answer_terms & terms(result.get("text", ""))) / max(len(answer_terms), 1)
        return (
            overlap,
            1 if hints.get("scheme") and result.get("scheme_slug") == hints["scheme"] else 0,
            1 if hints.get("fact") and result.get("fact_key") == hints["fact"] else 0,
            1 if result.get("source_type") == "scheme_page" else 0,
            1 if hints.get("amc_scope") and result.get("chunk_type") == "amc_overview" else 0,
        )

    primary = max(results, key=citation_rank)

    citations = [
        {
            "url": primary["source_url"],
            "title": primary["source_title"],
            "primary": True,
            "type": primary["chunk_type"],
        }
    ]
    for result in results[1:]:
        if result["source_url"] and result["source_url"] != primary["source_url"]:
            citations.append(
                {"url": result["source_url"], "title": result["source_title"], "primary": False, "type": result["chunk_type"]}
            )
        if len(citations) >= 3:
            break

    payload = {
        "question": question,
        "guardrail": guard,
        "answer": {
            "text": text,
            "mode": mode,
            "sentences": len(split_sentences(text)),
            "citations": citations,
            "primary_source": {"url": primary["source_url"], "title": primary["source_title"]},
            "last_updated": primary.get("fetched_date") or corpus_date(),
        },
        "retrieval": retrieval,
        "generation": {
            "prompt": prompt,
            "raw_response": raw,
            "model": meta.get("model"),
            "temperature": config.get("llm.temperature"),
            "usage": {k: v for k, v in meta.items() if k not in {"model"}},
            "error": error,
            "fallback": mode == "extractive",
        },
    }
    return finalize(payload, persist_log)


def finalize(payload: dict[str, Any], persist_log: bool) -> dict[str, Any]:
    payload["mode"] = payload["answer"]["mode"]
    if persist_log:
        # Logging is diagnostic only. A read-only or full disk must never turn
        # a valid answer into an HTTP 500 on a hosted container.
        try:
            log_dir = config.ensure_dir("logs", "generation")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            log_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
            payload["log_id"] = log_id
            safe = json.loads(json.dumps(payload, ensure_ascii=False, default=str))
            (log_dir / f"{log_id}.json").write_text(
                json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001
            log.exception("Could not persist the generation log")
    return payload


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    question = sys.argv[1] if len(sys.argv) > 1 else "What is the expense ratio of HDFC Flexi Cap Fund?"
    print(json.dumps(answer_question(question), indent=2, ensure_ascii=False))

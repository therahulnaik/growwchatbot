"""Stage 1 - Data loading.

Fetches the public Groww pages listed in ``config.yaml`` and stores an
explicit, normalised JSON snapshot for each page under ``data/raw/``.
The raw HTML is kept alongside it so the extraction can be audited.

Nothing in this stage calls an LLM: extraction is deterministic.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

from app import config

log = logging.getLogger(__name__)

# Headline facts pulled from Groww's server-side scheme payload. Each fact
# becomes a self-contained chunk later in stage 2.
FACT_SPECS: list[tuple[str, str, str]] = [
    ("expense_ratio", "Expense ratio", "%"),
    ("exit_load", "Exit load", ""),
    ("min_sip_investment", "Minimum SIP investment", "INR"),
    ("min_investment_amount", "Minimum lumpsum investment", "INR"),
    ("lock_in", "Lock-in period", ""),
    ("riskometer", "Riskometer", ""),
    ("benchmark_name", "Benchmark", ""),
    ("aum", "Fund size (AUM)", "INR crore"),
    ("fund_manager", "Fund manager", ""),
    ("fund_house", "Fund house", ""),
    ("registrar_agent", "Registrar and transfer agent", ""),
    ("launch_date", "Launch date", ""),
    ("stamp_duty", "Stamp duty", ""),
    ("portfolio_turnover", "Portfolio turnover", "%"),
    ("nav", "NAV", "INR"),
    ("nav_date", "NAV date", ""),
    ("category", "Category", ""),
    ("sub_category", "Sub-category", ""),
    ("plan_type", "Plan", ""),
    ("scheme_type", "Option", ""),
]

SCHEME_TEXT_SECTIONS = {
    "exit load, stamp duty and tax": "Exit load, stamp duty and tax",
    "investment objective": "Investment objective",
    "fund house": "Fund house",
    "minimum investments": "Minimum investments",
    "tax implication": "Tax implication",
    "about": "About the scheme",
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def now() -> datetime:
    return datetime.now(timezone.utc)


def allowed_urls() -> set[str]:
    """Only the URLs listed in config.yaml. Linked pages are never added."""
    return {str(source["url"]).strip() for source in config.get("ingest.sources", [])}


def fetch(url: str) -> str:
    """GET one allow-listed page. Does not follow links found in the HTML."""
    url = str(url).strip()
    if url not in allowed_urls():
        raise RuntimeError(f"Refusing to fetch a URL that is not in ingest.sources: {url}")
    headers = {
        "User-Agent": config.get("ingest.user_agent"),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    retries = int(config.get("ingest.retries", 2))
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=int(config.get("ingest.timeout_seconds", 30)),
                allow_redirects=False,
            )
            if response.is_redirect or response.is_permanent_redirect:
                raise RuntimeError(
                    f"Refusing redirect from {url} to {response.headers.get('Location')}"
                )
            response.raise_for_status()
            return response.text
        except Exception as exc:  # noqa: BLE001 - retry any fetch failure
            last_error = exc
            if attempt < retries:
                time.sleep(2 + attempt)
    raise RuntimeError(f"Could not fetch {url}: {last_error}")


def next_data(html: str) -> dict[str, Any]:
    match = re.search(
        r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S
    )
    if not match:
        raise ValueError("__NEXT_DATA__ payload not found")
    return json.loads(match.group(1))


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def text_of(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def clean_html_text(html: str) -> str:
    soup = soup_of(html)
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return text_of(soup)


def money(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number >= 1000:
        return f"{number:,.0f}"
    return f"{number:g}"


def fmt_lock_in(value: dict[str, Any] | None) -> str:
    if not value:
        return "No lock-in"
    years = value.get("years") or 0
    months = value.get("months") or 0
    days = value.get("days") or 0
    if not any([years, months, days]):
        return "No lock-in"
    parts = []
    if years:
        parts.append(f"{years} year{'s' if years != 1 else ''}")
    if months:
        parts.append(f"{months} month{'s' if months != 1 else ''}")
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    return " ".join(parts)


def detect_riskometer(html: str, fallback: str | None) -> str:
    text = clean_html_text(html)
    match = re.search(
        r"\b(Very High|Moderately High|Moderate|Low|High)\s+Risk\b", text
    )
    if match:
        return match.group(1)
    return (fallback or "").replace("Riskometer", "").strip() or "Not stated"


def meaningful(section: dict[str, Any]) -> bool:
    text = section["text"]
    if len(text) < int(config.get("chunking.section_min_chars", 40)):
        return False
    boilerplate = (
        "mutual funds",
        "start sip",
        "sip calculator",
        "compare funds",
        "filter funds",
    )
    low = text.lower()
    if len(text) < 120 and any(low.startswith(word) for word in boilerplate):
        return False
    return True


def html_sections(html: str, limit: int = 8) -> list[dict[str, str]]:
    """Heading-aware text extraction, filtered to scheme-relevant blocks."""
    soup = soup_of(html)
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    sections: list[dict[str, str]] = []
    for heading in soup.find_all(["h2", "h3", "h4"]):
        label = text_of(heading)
        key = re.sub(r"[^a-z ]", "", label.lower()).strip()
        if not any(key.startswith(prefix) for prefix in SCHEME_TEXT_SECTIONS):
            continue
        collected: list[str] = []
        for sibling in heading.find_all_next():
            if sibling.name in {"h2", "h3", "h4"} and sibling is not heading:
                break
            if sibling.name in {"p", "li", "div"}:
                text = text_of(sibling)
                if text and text not in collected and text != label:
                    collected.append(text)
            if sum(len(item) for item in collected) > 900:
                break
        body = " ".join(collected).strip()
        if not body:
            continue
        section = {
            "heading": SCHEME_TEXT_SECTIONS.get(key, label),
            "text": body,
        }
        if meaningful(section) and section not in sections:
            sections.append(section)
        if len(sections) >= limit:
            break
    return sections


def fact_value(scheme: dict[str, Any], key: str, unit: str) -> str | None:
    if key == "lock_in":
        return fmt_lock_in(scheme.get("lock_in"))
    if key == "riskometer":
        return None  # filled by caller from page text
    if key == "aum":
        value = scheme.get("aum")
        return f"INR {money(value)} crore" if value is not None else None
    if key == "nav":
        value = scheme.get("nav")
        return f"INR {money(value)}" if value is not None else None
    if key == "min_sip_investment":
        value = scheme.get("min_sip_investment")
        return f"INR {money(value)}" if value is not None else None
    if key == "min_investment_amount":
        value = scheme.get("min_investment_amount")
        return f"INR {money(value)}" if value is not None else None
    if key == "portfolio_turnover":
        value = scheme.get("portfolio_turnover")
        return f"{value}%" if value is not None else None
    if key == "expense_ratio":
        value = scheme.get("expense_ratio")
        return f"{value}%" if value is not None else None
    value = scheme.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return money(value) + (f" {unit}" if unit and unit != "INR" else "")
    return str(value).strip()


# --------------------------------------------------------------------------- #
# Page extractors
# --------------------------------------------------------------------------- #
def extract_scheme(source: dict, html: str, fetched_at: datetime) -> dict[str, Any]:
    data = next_data(html)["props"]["pageProps"]["mfServerSideData"]
    scheme_name = data.get("scheme_name") or source["id"]
    riskometer = detect_riskometer(html, data.get("nfo_risk"))

    managers = []
    for person in data.get("fund_manager_details") or []:
        name = person.get("person_name")
        if name and name not in managers:
            managers.append(name)
    manager_text = ", ".join(managers) or data.get("fund_manager") or "Not stated"

    facts: list[dict[str, Any]] = []
    for key, label, unit in FACT_SPECS:
        if key == "fund_manager":
            value = manager_text
        elif key == "riskometer":
            value = riskometer
        else:
            value = fact_value(data, key, unit)
        if value:
            facts.append({"key": key, "label": label, "value": value})

    sections = html_sections(html)
    description = data.get("description") or data.get("meta_desc") or ""
    if description:
        sections.insert(
            0,
            {
                "heading": "About the scheme",
                "text": re.sub(r"<[^>]+>", "", str(description)).strip(),
            },
        )

    return {
        "doc_id": source["id"],
        "source_id": source["id"],
        "type": source["type"],
        "url": source["url"],
        "title": data.get("meta_title") or scheme_name,
        "fetched_at": fetched_at.isoformat(),
        "fetched_date": fetched_at.strftime("%d %b %Y"),
        "scheme": {
            "name": scheme_name,
            "short_name": data.get("fund_name") or scheme_name,
            "amc": data.get("fund_house") or "HDFC Mutual Fund",
            "category": data.get("category"),
            "sub_category": data.get("sub_category"),
            "plan": data.get("plan_type"),
            "option": data.get("scheme_type"),
            "isin": data.get("isin"),
            "scheme_code": data.get("scheme_code"),
            "search_id": data.get("search_id"),
            "riskometer": riskometer,
            "benchmark": data.get("benchmark_name") or data.get("benchmark"),
            "expense_ratio": data.get("expense_ratio"),
            "exit_load": data.get("exit_load"),
            "min_sip_investment": data.get("min_sip_investment"),
            "min_lumpsum": data.get("min_investment_amount"),
            "lock_in": fmt_lock_in(data.get("lock_in")),
            "aum_crore": data.get("aum"),
            "fund_managers": managers,
            "launch_date": data.get("launch_date"),
            "registrar": data.get("registrar_agent"),
            "sid_url": data.get("sid_url"),
            "amc_page_url": data.get("amc_page_url"),
        },
        "facts": facts,
        "sections": [s for s in sections if meaningful(s)],
        "meta": {
            "description": data.get("meta_desc"),
            "nav_date": data.get("nav_date"),
            "statement_note": "Statement downloads are covered by the Groww help pages in this corpus.",
        },
    }


def extract_amc(source: dict, html: str, fetched_at: datetime) -> dict[str, Any]:
    pages = next_data(html)["props"]["pageProps"]["amcMainPageData"]
    key_info = pages[1].get("key_information", {})
    articles = pages[1].get("contentList", [])
    funds = pages[2].get("content", [])

    facts = [
        {"key": "fund_house", "label": "Fund house", "value": key_info.get("fund_house", "HDFC Mutual Fund")},
        {"key": "amc_incorporation", "label": "AMC incorporation date", "value": key_info.get("amc_incorporation_date", "Not stated")},
        {"key": "sponsor", "label": "Sponsor", "value": ", ".join(key_info.get("sponsor_name") or []) or "Not stated"},
        {"key": "trustee", "label": "Trustee", "value": key_info.get("trustee_organisation", "Not stated")},
        {"key": "md", "label": "Managing Director", "value": key_info.get("md") or key_info.get("ceo") or "Not stated"},
        {"key": "cio", "label": "Chief Investment Officer", "value": key_info.get("cio", "Not stated")},
        {"key": "compliance_officer", "label": "Compliance officer", "value": key_info.get("compliance_officer", "Not stated")},
        {"key": "investor_service_officer", "label": "Investor service officer", "value": key_info.get("investor_service_officer", "Not stated")},
        {"key": "registered_address", "label": "Registered address", "value": key_info.get("address", "Not stated")},
        {"key": "total_aum", "label": "Total AUM", "value": f"INR {money(key_info.get('total_aum'))} crore"},
    ]

    sections = []
    for article in articles:
        body = clean_html_text(article.get("content", ""))
        if len(body) > 80:
            sections.append({"heading": article.get("title", "About HDFC Mutual Fund"), "text": body})

    return {
        "doc_id": source["id"],
        "source_id": source["id"],
        "type": source["type"],
        "url": source["url"],
        "title": "HDFC Mutual Fund - AMC overview",
        "fetched_at": fetched_at.isoformat(),
        "fetched_date": fetched_at.strftime("%d %b %Y"),
        "scheme": None,
        "facts": facts,
        "sections": sections,
        "schemes": [
            {
                "name": fund.get("fund_name") or fund.get("scheme_name"),
                "search_id": fund.get("search_id"),
                "category": fund.get("category"),
                "sub_category": fund.get("sub_category"),
                "expense_ratio": fund.get("expense_ratio"),
                "exit_load": (fund.get("exit_load") or "").strip(),
                "min_sip": fund.get("min_sip_investment"),
                "aum_crore": fund.get("aum"),
            }
            for fund in funds
        ],
        "meta": {"total_schemes_on_page": pages[2].get("total_results")},
    }


def extract_help(source: dict, html: str, fetched_at: datetime) -> dict[str, Any]:
    soup = soup_of(html)
    for tag in soup(["script", "style", "noscript", "svg", "header", "nav", "footer"]):
        tag.decompose()

    title_tag = soup.select_one("h1.qap761Title") or (soup.find_all("h1") or [None])[-1]
    title = text_of(title_tag) if title_tag else source["id"]
    lines = [line.strip() for line in soup.get_text("\n").splitlines()]
    matches = [i for i, line in enumerate(lines) if title in line]
    start = matches[-1] if matches else 0
    end = next(
        (i for i, line in enumerate(lines) if line.lower().startswith("was the answer helpful")),
        len(lines),
    )
    body_lines = [line for line in lines[start:end] if line]
    body = " ".join(body_lines)
    body = re.sub(r"\s+", " ", body).strip()
    while body.startswith(title):
        body = body[len(title):].lstrip(" :-|")

    sections = [{"heading": title, "text": body}] if body else []
    return {
        "doc_id": source["id"],
        "source_id": source["id"],
        "type": source["type"],
        "url": source["url"],
        "title": f"{title} | Groww Help",
        "fetched_at": fetched_at.isoformat(),
        "fetched_date": fetched_at.strftime("%d %b %Y"),
        "scheme": None,
        "facts": [],
        "sections": sections,
        "meta": {"category": source.get("category", "statement")},
    }


def extract_blog(source: dict, html: str, fetched_at: datetime) -> dict[str, Any]:
    data = next_data(html)["props"]["pageProps"]["blogData"]
    soup = soup_of(data.get("content") or "")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    sections: list[dict[str, str]] = []
    heading = "Overview"
    parts: list[str] = []
    for node in list(soup.children):
        if getattr(node, "name", None) in {"h2", "h3", "h4"}:
            if parts:
                sections.append({"heading": heading, "text": " ".join(parts)})
            heading = text_of(node)
            parts = []
        else:
            text = text_of(node) if hasattr(node, "get_text") else str(node).strip()
            if text:
                parts.append(text)
    if parts:
        sections.append({"heading": heading, "text": " ".join(parts)})

    return {
        "doc_id": source["id"],
        "source_id": source["id"],
        "type": source["type"],
        "url": source["url"],
        "title": data.get("title") or source.get("title", source["id"]),
        "fetched_at": fetched_at.isoformat(),
        "fetched_date": fetched_at.strftime("%d %b %Y"),
        "scheme": None,
        "facts": [],
        "sections": [s for s in sections if meaningful(s)],
        "meta": {
            "publisher": "Groww",
            "published_at": data.get("published_at") or data.get("published_date_legacy"),
            "updated_at": data.get("updated_at") or data.get("modified_date_legacy"),
        },
    }


def extract_generic(source: dict, html: str, fetched_at: datetime) -> dict[str, Any]:
    soup = soup_of(html)
    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer"]):
        tag.decompose()
    title_tag = soup.find("h1")
    title = text_of(title_tag) if title_tag else source.get("title", source["id"])
    container = soup.find("main") or soup.find("article") or soup.body or soup
    body = text_of(container)
    sections = [{"heading": title, "text": body}] if len(body) > 80 else []
    return {
        "doc_id": source["id"],
        "source_id": source["id"],
        "type": source["type"],
        "url": source["url"],
        "title": source.get("title") or title,
        "fetched_at": fetched_at.isoformat(),
        "fetched_date": fetched_at.strftime("%d %b %Y"),
        "scheme": None,
        "facts": [],
        "sections": sections,
        "meta": {"publisher": source.get("publisher")},
    }


EXTRACTORS = {
    "scheme_page": extract_scheme,
    "amc_page": extract_amc,
    "help_faq": extract_help,
    "blog_article": extract_blog,
    "generic": extract_generic,
}


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def run() -> dict[str, Any]:
    raw_dir = config.ensure_dir("raw")
    html_dir = config.ensure_dir("raw", "html")
    save_html = bool(config.get("ingest.save_raw_html", True))
    delay = float(config.get("ingest.delay_seconds", 1.0))

    documents: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for source in config.get("ingest.sources", []):
        log.info("Loading %s", source["url"])
        fetched_at = now()
        try:
            html = fetch(source["url"])
            if save_html:
                (html_dir / f"{source['id']}.html").write_text(html, encoding="utf-8")
            extractor = EXTRACTORS[source["type"]]
            document = extractor(source, html, fetched_at)
            document["content_hash"] = hashlib.sha256(html.encode("utf-8")).hexdigest()[:16]
            document["bytes"] = len(html.encode("utf-8"))
            path = raw_dir / f"{source['id']}.json"
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
            documents.append(
                {
                    "doc_id": document["doc_id"],
                    "type": document["type"],
                    "title": document["title"],
                    "url": document["url"],
                    "fetched_date": document["fetched_date"],
                    "sections": len(document["sections"]),
                    "facts": len(document["facts"]),
                    "bytes": document["bytes"],
                    "file": str(path.relative_to(config.ROOT)),
                }
            )
        except Exception as exc:  # noqa: BLE001 - record and continue
            log.exception("Failed to load %s", source["url"])
            failures.append({"source_id": source["id"], "url": source["url"], "error": str(exc)})
        time.sleep(delay)

    index = {
        "stage": "1_data_loading",
        "created_at": now().isoformat(),
        "source_count": len(documents),
        "documents": documents,
        "failures": failures,
    }
    (raw_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return index


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    print(json.dumps(run(), indent=2))

import json
from pathlib import Path
import re
from string import Template

from src.clients.ai_client import AIClient, QuotaExceededError
from src.utils.logger import get_logger

logger = get_logger(__name__)

_PROMPTS_DIR = Path(__file__).parent.parent.parent / "prompts"


class QualityRejectedError(Exception):
    """Raised when the editorial analysis rejects an article on quality grounds."""


def _load_prompt(filename: str) -> str:
    """Load a prompt template from the prompts/ directory."""
    path = _PROMPTS_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    return path.read_text(encoding="utf-8")


def _interpolate(template_str: str, variables: dict) -> str:
    """
    Substitute $variables in the template string using safe_substitute.

    safe_substitute leaves unknown $vars unchanged — safe for JSON
    examples in prompt text that contain ${} or $field patterns.
    """
    return Template(template_str).safe_substitute(variables)


def _word_count(html: str) -> int:
    """Count visible words in generated HTML content."""
    text = re.sub(r"<[^>]+>", " ", html)
    return len(re.findall(r"\b\w+[\w'-]*\b", text, flags=re.UNICODE))


def _normalize_approved_tags(package: dict, article: dict, config: dict) -> None:
    """Keep 3-5 canonical approved tags, filling omissions deterministically."""
    quality_config = config.get("content_quality", {})
    min_tags = int(quality_config.get("min_tags", 3))
    max_tags = int(quality_config.get("max_tags", 5))
    approved = [str(tag).strip() for tag in article.get("approved_tags", []) if str(tag).strip()]
    approved_by_key = {tag.casefold(): tag for tag in approved}
    normalized = []

    raw_tags = package.get("tags", [])
    if not isinstance(raw_tags, list):
        raw_tags = []
    for raw_tag in raw_tags:
        canonical = approved_by_key.get(str(raw_tag).strip().casefold())
        if canonical and canonical not in normalized:
            normalized.append(canonical)

    for canonical in approved:
        if len(normalized) >= min_tags:
            break
        if canonical not in normalized:
            normalized.append(canonical)

    package["tags"] = normalized[:max_tags]


def validate_content(content: dict, article: dict, config: dict) -> list[str]:
    """Return the quality problems found in a generated content package."""
    quality_config = config.get("content_quality", {})
    min_linkedin_chars = int(quality_config.get("min_linkedin_chars", 700))
    min_article_words = int(quality_config.get("min_article_words", 800))
    min_tags = int(quality_config.get("min_tags", 3))
    max_tags = int(quality_config.get("max_tags", 5))

    linkedin = content.get("linkedin", {})
    wordpress = content.get("wordpress", {})
    approved_tags = set(article.get("approved_tags", []))
    errors = []

    for language in ("pt", "en"):
        if len(linkedin.get(language, "").strip()) < min_linkedin_chars:
            errors.append(f"LinkedIn {language} shorter than {min_linkedin_chars} characters")

        article_html = wordpress.get(f"content_{language}", "")
        if _word_count(article_html) < min_article_words:
            errors.append(f"WordPress {language} shorter than {min_article_words} words")

        if article.get("url", "") not in article_html:
            errors.append(f"WordPress {language} is missing the source URL")

    tags = wordpress.get("tags", [])
    if not isinstance(tags, list) or not min_tags <= len(tags) <= max_tags:
        errors.append(f"WordPress tags must contain {min_tags}-{max_tags} items")
    elif approved_tags and not set(tags).issubset(approved_tags):
        errors.append("WordPress tags include values outside the approved taxonomy")

    return errors


def _validate_language_package(package: dict, article: dict, config: dict) -> list[str]:
    """Return quality problems for one language-specific content package."""
    quality_config = config.get("content_quality", {})
    min_linkedin_chars = int(quality_config.get("min_linkedin_chars", 700))
    min_article_words = int(quality_config.get("min_article_words", 850))
    min_tags = int(quality_config.get("min_tags", 3))
    max_tags = int(quality_config.get("max_tags", 5))
    approved_tags = set(article.get("approved_tags", []))
    errors = []

    if len(package.get("linkedin", "").strip()) < min_linkedin_chars:
        errors.append(f"LinkedIn shorter than {min_linkedin_chars} characters")

    article_html = package.get("content", "")
    if _word_count(article_html) < min_article_words:
        errors.append(f"WordPress article shorter than {min_article_words} words")

    if article.get("url", "") not in article_html:
        errors.append("WordPress article is missing the source URL")

    focus_keyword = package.get("focus_keyword", "").strip()
    title = package.get("title", "").strip()
    meta_description = package.get("meta_description", "").strip()
    excerpt = package.get("excerpt", "").strip()
    slug = package.get("slug", "").strip()

    if not focus_keyword:
        errors.append("WordPress article is missing a focus keyword")
    else:
        focus_keyword_lower = focus_keyword.lower()
        for field_name, value in (
            ("title", title),
            ("content", article_html),
            ("meta description", meta_description),
        ):
            if focus_keyword_lower not in value.lower():
                errors.append(f"Focus keyword is missing from the {field_name}")

    if not title or len(title) > 60:
        errors.append("WordPress title must contain 1-60 characters")
    if not meta_description or len(meta_description) > 155:
        errors.append("WordPress meta description must contain 1-155 characters")
    if not excerpt or len(excerpt) > 150:
        errors.append("WordPress excerpt must contain 1-150 characters")
    if not slug or len(slug) > 60 or " " in slug:
        errors.append("WordPress slug must be URL-friendly and at most 60 characters")
    if article_html.count("<h2>") < 5:
        errors.append("WordPress article must contain all required H2 sections")
    if "<!-- internal-link:" not in article_html:
        errors.append("WordPress article is missing an internal-link placeholder")

    tags = package.get("tags", [])
    if not isinstance(tags, list) or not min_tags <= len(tags) <= max_tags:
        errors.append(f"WordPress tags must contain {min_tags}-{max_tags} items")
    elif approved_tags and not set(tags).issubset(approved_tags):
        errors.append("WordPress tags include values outside the approved taxonomy")

    return errors


def analyze_article(article: dict, client: AIClient, config: dict) -> dict | None:
    """
    Run the analysis prompt against the article and return parsed JSON.

    Returns None on any error.
    """
    ai_config = config.get("ai", {})
    max_body_chars = int(ai_config.get("analyze_max_body_chars", 4000))
    temperature = float(ai_config.get("temperature_analysis", 0.3))
    max_tokens = int(ai_config.get("max_tokens_analysis", 1500))

    try:
        template_str = _load_prompt("01_analyze_and_insight.txt")
    except FileNotFoundError as exc:
        logger.error("Could not load analysis prompt: %s", exc)
        return None

    published_at = article.get("published_at", "")
    if hasattr(published_at, "isoformat"):
        published_at = published_at.isoformat()

    variables = {
        "title": article.get("title", ""),
        "source_name": article.get("source_name", ""),
        "published_at": str(published_at),
        "summary": article.get("summary", "")[:500],
        "body": article.get("body", "")[:max_body_chars],
    }

    prompt = _interpolate(template_str, variables)

    try:
        result = client.call_json(prompt, temperature=temperature, max_tokens=max_tokens)
        return result
    except QuotaExceededError:
        raise  # Propagate up to main loop to stop execution
    except Exception as exc:
        # Trim very long API error responses
        msg = str(exc)
        if len(msg) > 200:
            msg = msg[:200] + "..."
        logger.error("Analysis failed for '%s': %s", article.get("title", "?")[:50], msg)
        return None


def _generate_language_content(
    article: dict,
    analysis: dict,
    client: AIClient,
    config: dict,
    language_code: str,
    language_name: str,
) -> dict | None:
    """Generate and validate the complete content package for one language."""
    ai_config = config.get("ai", {})
    temperature = float(ai_config.get("temperature_generation", 0.7))
    max_tokens = int(ai_config.get("max_tokens_generation", 8192))

    try:
        template_str = _load_prompt("03_generate_single_language.txt")
    except FileNotFoundError as exc:
        logger.error("Could not load single-language generation prompt: %s", exc)
        return None

    # Format key_facts list as bullet points
    key_facts = analysis.get("key_facts", [])
    if isinstance(key_facts, list):
        key_facts_str = "\n".join(f"- {fact}" for fact in key_facts)
    else:
        key_facts_str = str(key_facts)

    variables = {
        "main_topic": analysis.get("main_topic", ""),
        "editorial_topic": article.get("editorial_topic", "Tecnologia e Negócios"),
        "approved_tags": ", ".join(article.get("approved_tags", ["Technology"])),
        "language_code": language_code,
        "language_name": language_name,
        "target_article_words": config.get("content_quality", {}).get("target_article_words", 1000),
        "min_article_words": config.get("content_quality", {}).get("min_article_words", 850),
        "key_facts": key_facts_str,
        "strategic_insight": analysis.get("strategic_insight", ""),
        "business_application": analysis.get("business_application", ""),
        "industry_impact": analysis.get("industry_impact", ""),
        "content_angle": analysis.get("content_angle", ""),
        "urgency": analysis.get("urgency", "medium"),
        "title": article.get("title", ""),
        "source_name": article.get("source_name", ""),
        "source_url": article.get("url", ""),
    }

    prompt = _interpolate(template_str, variables)

    try:
        result = client.call_json(prompt, temperature=temperature, max_tokens=max_tokens)
        _normalize_approved_tags(result, article, config)
        validation_errors = _validate_language_package(result, article, config)
        if not validation_errors:
            return result

        logger.warning(
            "Generated %s content failed validation: %s",
            language_code,
            "; ".join(validation_errors),
        )
        current_word_count = _word_count(result.get("content", ""))
        min_article_words = int(
            config.get("content_quality", {}).get("min_article_words", 850)
        )
        revision_prompt = (
            "MANDATORY EXPANSION — revise the previous JSON below. "
            f"The {language_name} article has {current_word_count} visible words and needs at least {min_article_words}. "
            "Keep all valid material, then expand the article with concrete business implications, examples, analysis, and the forward-looking section. "
            "Do not remove the source URL, required headings, metadata, tags, or LinkedIn post. "
            "Return the complete revised JSON only.\n\n"
            "PREVIOUS JSON:\n"
            f"{json.dumps(result, ensure_ascii=False)}\n\n"
            "VALIDATION REQUIREMENTS:\n"
            f"Each LinkedIn post must have at least {config.get('content_quality', {}).get('min_linkedin_chars', 700)} characters. "
            f"The WordPress article must have at least {min_article_words} visible words. "
            "Use complete paragraphs in each section and choose only approved tags."
        )
        result = client.call_json(revision_prompt, temperature=temperature, max_tokens=max_tokens)
        _normalize_approved_tags(result, article, config)
        validation_errors = _validate_language_package(result, article, config)
        if validation_errors:
            logger.error(
                "Regenerated %s content failed validation: %s",
                language_code,
                "; ".join(validation_errors),
            )
            return None
        return result
    except QuotaExceededError:
        raise  # Propagate up to main loop to stop execution
    except Exception as exc:
        msg = str(exc)
        if len(msg) > 200:
            msg = msg[:200] + "..."
        logger.error(
            "%s content generation failed for '%s': %s",
            language_code,
            article.get("title", "?")[:50],
            msg,
        )
        return None


def generate_content(article: dict, analysis: dict, client: AIClient, config: dict) -> dict | None:
    """Generate full Portuguese and English content in independent API calls."""
    pt_content = _generate_language_content(
        article, analysis, client, config, "pt", "Brazilian Portuguese"
    )
    if pt_content is None:
        return None

    en_content = _generate_language_content(
        article, analysis, client, config, "en", "English"
    )
    if en_content is None:
        return None

    return {
        "linkedin": {
            "pt": pt_content.get("linkedin", ""),
            "en": en_content.get("linkedin", ""),
            "hashtags_pt": pt_content.get("hashtags", []),
            "hashtags_en": en_content.get("hashtags", []),
        },
        "wordpress": {
            "title_pt": pt_content.get("title", ""),
            "title_en": en_content.get("title", ""),
            "content_pt": pt_content.get("content", ""),
            "content_en": en_content.get("content", ""),
            "excerpt_pt": pt_content.get("excerpt", ""),
            "excerpt_en": en_content.get("excerpt", ""),
            "slug": pt_content.get("slug", ""),
            "slug_pt": pt_content.get("slug", ""),
            "slug_en": en_content.get("slug", ""),
            "meta_description_pt": pt_content.get("meta_description", ""),
            "meta_description_en": en_content.get("meta_description", ""),
            "focus_keyword": pt_content.get("focus_keyword", ""),
            "focus_keyword_pt": pt_content.get("focus_keyword", ""),
            "focus_keyword_en": en_content.get("focus_keyword", ""),
            "tags": pt_content.get("tags", []),
            "tags_pt": pt_content.get("tags", []),
            "tags_en": en_content.get("tags", []),
        },
    }


def run_pipeline(article: dict, client: AIClient, config: dict) -> dict | None:
    """
    Run the full two-step generation pipeline for an article.

    Returns {"analysis": dict, "content": dict} or None when a recoverable
    generation failure occurs. Raises QualityRejectedError for editorial rejects.
    """
    title_preview = article.get("title", "")[:80]
    logger.info("Analyzing: %s", title_preview)

    analysis = analyze_article(article, client, config)
    if analysis is None:
        logger.warning("Analysis returned None for: %s", title_preview)
        return None

    passes_quality = analysis.get("passes_quality", True)
    if not passes_quality:
        rejection_reason = analysis.get("rejection_reason", "No reason provided")
        logger.info("Article rejected — %s: %s", rejection_reason, title_preview)
        raise QualityRejectedError(rejection_reason)

    quality_score = analysis.get("quality_score", "?")
    urgency = analysis.get("urgency", "?")
    logger.info("Quality score: %s | Urgency: %s", quality_score, urgency)

    logger.info("Generating content...")
    content = generate_content(article, analysis, client, config)
    if content is None:
        logger.warning("Content generation returned None for: %s", title_preview)
        return None

    logger.info("Content generated successfully for: %s", title_preview)
    return {"analysis": analysis, "content": content}

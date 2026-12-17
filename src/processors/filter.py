from src.utils.database import get_existing_article_ids
from src.utils.logger import get_logger

logger = get_logger(__name__)


def classify_editorial_topic(article: dict, editorial_config: dict) -> tuple[str, list[str]]:
    """Return the best matching editorial topic and its approved WordPress tags."""
    text = " ".join(
        [article.get("title", ""), article.get("summary", "")]
    ).lower()

    best_topic = editorial_config.get("default_topic", "Tecnologia e Negócios")
    best_tags = editorial_config.get("default_tags", ["Technology"])
    best_score = 0

    for topic in editorial_config.get("topics", []):
        matches = sum(
            keyword.lower() in text for keyword in topic.get("keywords", [])
        )
        if matches > best_score:
            best_score = matches
            best_topic = topic.get("label", best_topic)
            best_tags = topic.get("tags", best_tags)

    return best_topic, best_tags


def is_excluded_article(article: dict, excluded_title_terms: list[str]) -> bool:
    """Return True when the headline indicates consumer content outside the editorial scope."""
    title = article.get("title", "").lower()
    return any(term.lower() in title for term in excluded_title_terms)


def score_article(article: dict, keywords_config: dict, scoring_config: dict) -> float:
    """
    Calculate a relevance score for an article based on keyword matches.

    Scoring rules:
    - Primary keyword in title:   scoring_config['primary_in_title']
    - Primary keyword in summary: scoring_config['primary_in_summary']
    - Secondary keyword in title: scoring_config['secondary_in_title']
    - Secondary keyword in summary: scoring_config['secondary_in_summary']
    - Source weight >= weight_bonus_threshold: add weight_bonus (once)
    """
    primary_keywords = [kw.lower() for kw in keywords_config.get("primary", [])]
    secondary_keywords = [kw.lower() for kw in keywords_config.get("secondary", [])]

    title_lower = article.get("title", "").lower()
    summary_lower = article.get("summary", "").lower()

    primary_in_title = float(scoring_config.get("primary_in_title", 3.0))
    primary_in_summary = float(scoring_config.get("primary_in_summary", 1.5))
    secondary_in_title = float(scoring_config.get("secondary_in_title", 1.0))
    secondary_in_summary = float(scoring_config.get("secondary_in_summary", 0.5))
    weight_bonus_threshold = float(scoring_config.get("weight_bonus_threshold", 1.4))
    weight_bonus = float(scoring_config.get("weight_bonus", 1.0))

    score = 0.0

    for kw in primary_keywords:
        if kw in title_lower:
            score += primary_in_title
        if kw in summary_lower:
            score += primary_in_summary

    for kw in secondary_keywords:
        if kw in title_lower:
            score += secondary_in_title
        if kw in summary_lower:
            score += secondary_in_summary

    source_weight = float(article.get("source_weight", 1.0))
    if source_weight >= weight_bonus_threshold:
        score += weight_bonus

    return round(score, 2)


def filter_articles(articles: list[dict], config: dict) -> list[dict]:
    """
    Filter and rank articles:
    1. Skip articles already in the DB (previously seen).
    2. Deduplicate within this run by article id.
    3. Score each article.
    4. Keep only articles that meet min_keyword_score.
    5. Sort by score descending and return top max_articles_after_filter.
    """
    filter_config = config.get("filter", {})
    min_score = float(filter_config.get("min_keyword_score", 2.0))
    max_articles = int(filter_config.get("max_articles_after_filter", 20))
    excluded_title_terms = filter_config.get("excluded_title_terms", [])

    keywords_config = config.get("keywords", {})
    scoring_config = config.get("scoring", {})
    editorial_config = config.get("editorial", {})

    seen_ids: set[str] = set()
    scored: list[dict] = []
    existing_ids = get_existing_article_ids([article["id"] for article in articles])

    for article in articles:
        article_id = article["id"]

        # Skip duplicates within this run
        if article_id in seen_ids:
            continue
        seen_ids.add(article_id)

        # Skip articles already processed in previous runs
        if article_id in existing_ids:
            logger.debug("Skipping already-seen article: %s", article.get("title", article_id))
            continue

        if is_excluded_article(article, excluded_title_terms):
            logger.debug("Skipping excluded article: %s", article.get("title", article_id))
            continue

        score = score_article(article, keywords_config, scoring_config)
        article["keyword_score"] = score
        topic, tags = classify_editorial_topic(article, editorial_config)
        article["editorial_topic"] = topic
        article["approved_tags"] = tags

        if score >= min_score:
            scored.append(article)

    scored.sort(key=lambda a: a["keyword_score"], reverse=True)

    result = scored[:max_articles]
    logger.info(
        "Filter: %d/%d articles passed (score >= %.1f), returning top %d",
        len(scored),
        len(articles),
        min_score,
        len(result),
    )
    return result

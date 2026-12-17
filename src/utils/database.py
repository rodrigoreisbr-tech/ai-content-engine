"""Persistent processing state stored in Supabase Postgres."""

import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.utils.logger import get_logger

logger = get_logger(__name__)
_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "supabase" / "schema.sql"


def _database_url() -> str:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is required. Use the Supabase Postgres pooler connection string."
        )
    return database_url


def get_connection() -> psycopg.Connection:
    """Open a short-lived TLS connection to Supabase Postgres."""
    return psycopg.connect(_database_url(), row_factory=dict_row, connect_timeout=15)


def init_db() -> None:
    """Create or reconcile the application schema in Supabase."""
    schema = _SCHEMA_PATH.read_text(encoding="utf-8")
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(schema)
    logger.debug("Supabase database schema initialized.")


def article_exists(article_id: str) -> bool:
    """Return True when an article has reached a terminal processing state."""
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT status FROM ai_content_articles WHERE id = %s", (article_id,))
            row = cursor.fetchone()
    return row is not None and row["status"] in {
        "processed", "discarded", "publishing", "review_required",
    }


def get_existing_article_ids(article_ids: list[str]) -> set[str]:
    """Return terminal article IDs in one remote query."""
    if not article_ids:
        return set()
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id FROM ai_content_articles
                WHERE id = ANY(%s)
                  AND status = ANY(%s)
                """,
                (
                    article_ids,
                    ["processed", "discarded", "publishing", "review_required"],
                ),
            )
            return {row["id"] for row in cursor.fetchall()}


def save_article(article: dict) -> None:
    """Insert an article unless its URL or identifier is already known."""
    published_at = article.get("published_at")
    if hasattr(published_at, "isoformat"):
        published_at = published_at.isoformat()
    elif published_at:
        published_at = str(published_at)
    else:
        published_at = None

    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO ai_content_articles
                    (id, url, title, source_name, published_at, keyword_score, status)
                VALUES (%s, %s, %s, %s, %s, %s, 'raw')
                ON CONFLICT DO NOTHING
                """,
                (article["id"], article.get("url", ""), article.get("title", ""),
                 article.get("source_name", ""), published_at, article.get("keyword_score", 0.0)),
            )


def update_article_status(article_id: str, status: str) -> None:
    """Update the processing state for one source article."""
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("UPDATE ai_content_articles SET status = %s WHERE id = %s", (status, article_id))


def save_generated_content(content: dict) -> None:
    """Upsert generated content and WordPress publication identifiers."""
    values = (
        content.get("id"), content.get("article_id"), content.get("linkedin_pt"),
        content.get("linkedin_en"), Jsonb(content.get("hashtags_pt", [])),
        Jsonb(content.get("hashtags_en", [])), content.get("wp_title_pt"),
        content.get("wp_title_en"), content.get("wp_content_pt"), content.get("wp_content_en"),
        content.get("wp_slug"), content.get("wp_slug_pt"), content.get("wp_slug_en"),
        content.get("wp_meta_description_pt"), content.get("wp_meta_description_en"),
        content.get("wp_focus_keyword"), content.get("wp_focus_keyword_pt"),
        content.get("wp_focus_keyword_en"), Jsonb(content.get("wp_tags", [])),
        Jsonb(content.get("wp_tags_pt", [])), Jsonb(content.get("wp_tags_en", [])),
        content.get("strategic_insight"), content.get("business_application"),
        content.get("mode", "draft"), content.get("wp_media_id"),
        content.get("wp_post_id_pt"), content.get("wp_post_url_pt"),
        content.get("wp_post_id_en"), content.get("wp_post_url_en"),
    )
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO ai_content_generated_content (
                    id, article_id, linkedin_pt, linkedin_en, hashtags_pt, hashtags_en,
                    wp_title_pt, wp_title_en, wp_content_pt, wp_content_en,
                    wp_slug, wp_slug_pt, wp_slug_en, wp_meta_description_pt,
                    wp_meta_description_en, wp_focus_keyword, wp_focus_keyword_pt,
                    wp_focus_keyword_en, wp_tags, wp_tags_pt, wp_tags_en,
                    strategic_insight, business_application, mode, wp_media_id,
                    wp_post_id_pt, wp_post_url_pt, wp_post_id_en, wp_post_url_en
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (id) DO UPDATE SET
                    linkedin_pt = EXCLUDED.linkedin_pt, linkedin_en = EXCLUDED.linkedin_en,
                    hashtags_pt = EXCLUDED.hashtags_pt, hashtags_en = EXCLUDED.hashtags_en,
                    wp_title_pt = EXCLUDED.wp_title_pt, wp_title_en = EXCLUDED.wp_title_en,
                    wp_content_pt = EXCLUDED.wp_content_pt, wp_content_en = EXCLUDED.wp_content_en,
                    wp_slug = EXCLUDED.wp_slug, wp_slug_pt = EXCLUDED.wp_slug_pt,
                    wp_slug_en = EXCLUDED.wp_slug_en,
                    wp_meta_description_pt = EXCLUDED.wp_meta_description_pt,
                    wp_meta_description_en = EXCLUDED.wp_meta_description_en,
                    wp_focus_keyword = EXCLUDED.wp_focus_keyword,
                    wp_focus_keyword_pt = EXCLUDED.wp_focus_keyword_pt,
                    wp_focus_keyword_en = EXCLUDED.wp_focus_keyword_en,
                    wp_tags = EXCLUDED.wp_tags, wp_tags_pt = EXCLUDED.wp_tags_pt,
                    wp_tags_en = EXCLUDED.wp_tags_en,
                    strategic_insight = EXCLUDED.strategic_insight,
                    business_application = EXCLUDED.business_application,
                    mode = EXCLUDED.mode, wp_media_id = EXCLUDED.wp_media_id,
                    wp_post_id_pt = EXCLUDED.wp_post_id_pt,
                    wp_post_url_pt = EXCLUDED.wp_post_url_pt,
                    wp_post_id_en = EXCLUDED.wp_post_id_en,
                    wp_post_url_en = EXCLUDED.wp_post_url_en
                """,
                values,
            )


def clear_db(table: str = "all") -> dict:
    """Delete records from the selected Supabase application table."""
    valid = {"articles", "content", "all"}
    if table not in valid:
        raise ValueError(f"table must be one of {valid}")
    deleted = {"articles": 0, "generated_content": 0}
    with get_connection() as conn:
        with conn.cursor() as cursor:
            if table in ("content", "all"):
                cursor.execute("DELETE FROM ai_content_generated_content")
                deleted["generated_content"] = cursor.rowcount
            if table in ("articles", "all"):
                cursor.execute("DELETE FROM ai_content_articles")
                deleted["articles"] = cursor.rowcount
    logger.info("Supabase records cleared — %s", deleted)
    return deleted


def get_recent_articles(limit: int = 10) -> list[dict]:
    """Return the most recently collected source articles."""
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT id, title, source_name, keyword_score, status, collected_at
                   FROM ai_content_articles ORDER BY collected_at DESC LIMIT %s""",
                (limit,),
            )
            return list(cursor.fetchall())

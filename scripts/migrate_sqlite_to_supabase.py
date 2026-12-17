"""One-time migration from the legacy SQLite database to Supabase Postgres."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from src.utils.database import init_db  # noqa: E402


def _json_list(value: str | None) -> list:
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def migrate(sqlite_path: Path, dry_run: bool = False) -> tuple[int, int]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(sqlite_path)
    source = sqlite3.connect(sqlite_path)
    source.row_factory = sqlite3.Row
    try:
        articles = source.execute("SELECT * FROM articles ORDER BY collected_at").fetchall()
        generated = source.execute("SELECT * FROM generated_content ORDER BY created_at").fetchall()
    finally:
        source.close()

    if dry_run:
        return len(articles), len(generated)

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL is required")

    init_db()
    with psycopg.connect(database_url) as target:
        with target.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO ai_content_articles
                    (id, url, title, source_name, published_at, collected_at, keyword_score, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    url = EXCLUDED.url, title = EXCLUDED.title,
                    source_name = EXCLUDED.source_name, published_at = EXCLUDED.published_at,
                    collected_at = EXCLUDED.collected_at,
                    keyword_score = EXCLUDED.keyword_score, status = EXCLUDED.status
                """,
                [
                    (row["id"], row["url"], row["title"], row["source_name"],
                     row["published_at"], row["collected_at"], row["keyword_score"], row["status"])
                    for row in articles
                ],
            )
            cursor.executemany(
                """
                INSERT INTO ai_content_generated_content (
                    id, article_id, linkedin_pt, linkedin_en, hashtags_pt, hashtags_en,
                    wp_title_pt, wp_title_en, wp_content_pt, wp_content_en,
                    wp_slug, wp_slug_pt, wp_slug_en, wp_meta_description_pt,
                    wp_meta_description_en, wp_focus_keyword, wp_focus_keyword_pt,
                    wp_focus_keyword_en, wp_tags, wp_tags_pt, wp_tags_en,
                    strategic_insight, business_application, created_at, mode,
                    wp_post_id_pt, wp_post_url_pt, wp_post_id_en, wp_post_url_en
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    (
                        row["id"], row["article_id"], row["linkedin_pt"], row["linkedin_en"],
                        Jsonb(_json_list(row["hashtags_pt"])), Jsonb(_json_list(row["hashtags_en"])),
                        row["wp_title_pt"], row["wp_title_en"], row["wp_content_pt"], row["wp_content_en"],
                        row["wp_slug"], row["wp_slug_pt"], row["wp_slug_en"],
                        row["wp_meta_description_pt"], row["wp_meta_description_en"],
                        row["wp_focus_keyword"], row["wp_focus_keyword_pt"], row["wp_focus_keyword_en"],
                        Jsonb(_json_list(row["wp_tags"])), Jsonb(_json_list(row["wp_tags_pt"])),
                        Jsonb(_json_list(row["wp_tags_en"])), row["strategic_insight"],
                        row["business_application"], row["created_at"], row["mode"],
                        row["wp_post_id_pt"], row["wp_post_url_pt"],
                        row["wp_post_id_en"], row["wp_post_url_en"],
                    )
                    for row in generated
                ],
            )
    return len(articles), len(generated)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--sqlite",
        type=Path,
        default=PROJECT_ROOT / "data" / "content_engine.db",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    article_count, content_count = migrate(args.sqlite, args.dry_run)
    action = "Would migrate" if args.dry_run else "Migrated"
    print(f"{action} {article_count} articles and {content_count} generated records.")


if __name__ == "__main__":
    main()

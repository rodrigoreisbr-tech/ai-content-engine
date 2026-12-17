"""
AI Content Engine — Main CLI Entry Point

Usage:
    python main.py [--limit N] [--mode draft|review] [--dry-run] [--status] [--config PATH]
"""

import argparse
import atexit
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Load .env file before importing modules that read env vars
load_dotenv()

from src.clients.ai_client import AIClient, QuotaExceededError
from src.collectors.rss_collector import collect_all_feeds
from src.generators.content_generator import QualityRejectedError, run_pipeline
from src.processors.filter import filter_articles
from src.publishers.wordpress_publisher import WordPressPublisher
from src.utils.database import (
    clear_db,
    get_recent_articles,
    init_db,
    save_article,
    save_generated_content,
    update_article_status,
)
from src.utils.image_handler import cleanup_temp_images, get_image
from src.utils.logger import get_logger

logger = get_logger(__name__)
atexit.register(cleanup_temp_images)


def load_config(path: str) -> dict:
    """Load and return the YAML configuration file."""
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def validate_env() -> None:
    """Check that required environment variables are set."""
    if not os.environ.get("OPENAI_API_KEY"):
        print(
            "\n[ERROR] OPENAI_API_KEY is not set.\n"
            "  1. Copy .env.example to .env\n"
            "  2. Add your OpenAI API key\n"
            "  3. Run again\n",
            file=sys.stderr,
        )
        sys.exit(1)
    if not os.environ.get("DATABASE_URL"):
        print("\n[ERROR] DATABASE_URL is not set for Supabase Postgres.\n", file=sys.stderr)
        sys.exit(1)


def save_output(
    article: dict,
    analysis: dict,
    content: dict,
    image_path: str | None,
    mode: str,
) -> str:
    """Serialize pipeline results to a JSON file and return the file path."""
    if os.environ.get("SAVE_LOCAL_OUTPUTS", "false").lower() not in {"1", "true", "yes"}:
        return "Supabase (local output disabled)"
    output_dir = Path("data/outputs")
    output_dir.mkdir(parents=True, exist_ok=True)

    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"{date_str}_{article['id']}.json"
    output_path = output_dir / filename

    published_at = article.get("published_at", "")
    if hasattr(published_at, "isoformat"):
        published_at = published_at.isoformat()
    else:
        published_at = str(published_at)

    wp = content.get("wordpress", {})
    linkedin = content.get("linkedin", {})

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "article": {
            "id": article["id"],
            "title": article.get("title", ""),
            "url": article.get("url", ""),
            "source_name": article.get("source_name", ""),
            "published_at": published_at,
            "keyword_score": article.get("keyword_score", 0.0),
        },
        "insight": {
            "strategic_insight": analysis.get("strategic_insight", ""),
            "business_application": analysis.get("business_application", ""),
            "industry_impact": analysis.get("industry_impact", ""),
            "urgency": analysis.get("urgency", ""),
            "content_angle": analysis.get("content_angle", ""),
            "quality_score": analysis.get("quality_score", 0),
        },
        "linkedin": {
            "pt": linkedin.get("pt", ""),
            "en": linkedin.get("en", ""),
            "hashtags_pt": linkedin.get("hashtags_pt", []),
            "hashtags_en": linkedin.get("hashtags_en", []),
        },
        "wordpress": {
            "title_pt": wp.get("title_pt", ""),
            "title_en": wp.get("title_en", ""),
            "content_pt": wp.get("content_pt", ""),
            "content_en": wp.get("content_en", ""),
            "excerpt_pt": wp.get("excerpt_pt", ""),
            "excerpt_en": wp.get("excerpt_en", ""),
            "slug": wp.get("slug", ""),
            "slug_pt": wp.get("slug_pt", wp.get("slug", "")),
            "slug_en": wp.get("slug_en", ""),
            "meta_description_pt": wp.get("meta_description_pt", ""),
            "meta_description_en": wp.get("meta_description_en", ""),
            "focus_keyword": wp.get("focus_keyword", ""),
            "focus_keyword_pt": wp.get("focus_keyword_pt", wp.get("focus_keyword", "")),
            "focus_keyword_en": wp.get("focus_keyword_en", ""),
            "tags": wp.get("tags", []),
            "tags_pt": wp.get("tags_pt", wp.get("tags", [])),
            "tags_en": wp.get("tags_en", []),
        },
        "image_path": image_path,
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    return str(output_path)


def show_status() -> None:
    """Print a table of the 10 most recently collected articles."""
    articles = get_recent_articles(10)
    if not articles:
        print("No articles in database yet.")
        return

    print(f"\n{'Status':<12} {'Score':>6}  {'Source':<20}  {'Title'}")
    print("-" * 90)
    for a in articles:
        title = (a.get("title") or "")[:55]
        source = (a.get("source_name") or "")[:18]
        score = a.get("keyword_score", 0.0) or 0.0
        status = (a.get("status") or "")[:10]
        print(f"{status:<12} {score:>6.1f}  {source:<20}  {title}")
    print()


def process_article(
    article: dict,
    client: AIClient,
    config: dict,
    mode: str,
    wp_publisher: "WordPressPublisher | None" = None,
) -> str:
    """
    Run the full pipeline for a single article.

    Saves the article to DB immediately, then runs AI pipeline.
    Returns the terminal or retryable processing outcome.
    """
    # Save to DB immediately so even failed articles are tracked
    save_article(article)

    try:
        pipeline_result = run_pipeline(article, client, config)
    except QualityRejectedError as exc:
        logger.info("Discarded by editorial quality filter: %s", exc)
        update_article_status(article["id"], "discarded")
        return "discarded"

    if pipeline_result is None:
        update_article_status(article["id"], "failed")
        return "failed"

    analysis = pipeline_result["analysis"]
    content = pipeline_result["content"]

    image_path = get_image(article, config)

    output_path = save_output(article, analysis, content, image_path, mode)
    logger.info("Saved output: %s", output_path)

    wp_content = content.get("wordpress", {})
    linkedin_content = content.get("linkedin", {})

    db_content = {
        "id": article["id"],
        "article_id": article["id"],
        "linkedin_pt": linkedin_content.get("pt", ""),
        "linkedin_en": linkedin_content.get("en", ""),
        "hashtags_pt": linkedin_content.get("hashtags_pt", []),
        "hashtags_en": linkedin_content.get("hashtags_en", []),
        "wp_title_pt": wp_content.get("title_pt", ""),
        "wp_title_en": wp_content.get("title_en", ""),
        "wp_content_pt": wp_content.get("content_pt", ""),
        "wp_content_en": wp_content.get("content_en", ""),
        "wp_slug": wp_content.get("slug", ""),
        "wp_slug_pt": wp_content.get("slug_pt", wp_content.get("slug", "")),
        "wp_slug_en": wp_content.get("slug_en", ""),
        "wp_meta_description_pt": wp_content.get("meta_description_pt", ""),
        "wp_meta_description_en": wp_content.get("meta_description_en", ""),
        "wp_focus_keyword": wp_content.get("focus_keyword", ""),
        "wp_focus_keyword_pt": wp_content.get("focus_keyword_pt", wp_content.get("focus_keyword", "")),
        "wp_focus_keyword_en": wp_content.get("focus_keyword_en", ""),
        "wp_tags": wp_content.get("tags", []),
        "wp_tags_pt": wp_content.get("tags_pt", wp_content.get("tags", [])),
        "wp_tags_en": wp_content.get("tags_en", []),
        "strategic_insight": analysis.get("strategic_insight", ""),
        "business_application": analysis.get("business_application", ""),
        "wp_media_id": None,
        "mode": mode,
        "wp_post_id_pt": None,
        "wp_post_url_pt": None,
        "wp_post_id_en": None,
        "wp_post_url_en": None,
    }

    if mode == "review" and wp_publisher is not None:
        # Mark the external side effect before calling WordPress. If the process
        # dies after a post is created but before Supabase is updated, the next
        # run will stop instead of publishing a duplicate.
        update_article_status(article["id"], "publishing")
        result = wp_publisher.publish_bilingual(
            content_package=content,
            image_path=image_path,
            config=config,
        )
        db_content["wp_media_id"] = result.get("media_id")

        if result.get("pt"):
            db_content["wp_post_id_pt"] = result["pt"]["post_id"]
            db_content["wp_post_url_pt"] = result["pt"]["url"]
            logger.info("Published WP draft PT: %s", result["pt"]["url"])

        if result.get("en"):
            db_content["wp_post_id_en"] = result["en"]["post_id"]
            db_content["wp_post_url_en"] = result["en"]["url"]
            logger.info("Published WP draft EN: %s", result["en"]["url"])

        if result.get("linked"):
            logger.info("Polylang: PT ↔ EN linked successfully")
        elif result.get("pt") and result.get("en"):
            logger.warning("Posts created but Polylang linking failed — link manually in wp-admin")

        if not result.get("pt") and not result.get("en"):
            logger.warning("WordPress publish failed for: %s", article.get("title", "?")[:60])
            save_generated_content(db_content)
            update_article_status(article["id"], "failed")
            return "failed"

        if not result.get("pt") or not result.get("en") or not result.get("linked") or not result.get("cross_links"):
            logger.warning("WordPress publication needs manual review for: %s", article.get("title", "?")[:60])
            save_generated_content(db_content)
            update_article_status(article["id"], "review_required")
            return "review_required"

    save_generated_content(db_content)
    update_article_status(article["id"], "processed")
    return "processed"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="AI Content Engine — Automated AI news to content pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=5,
        metavar="N",
        help="Maximum number of articles to process (default: 5)",
    )
    parser.add_argument(
        "--mode",
        choices=["draft", "review"],
        default="review",
        help="draft=save JSON only; review=publish to WordPress using configured status (default: review)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Collect and filter only — print what would be processed without making AI calls",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show last 10 processed articles from the database and exit",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        metavar="PATH",
        help="Path to config YAML file (default: config.yaml)",
    )
    parser.add_argument(
        "--clear-db",
        choices=["articles", "content", "all"],
        metavar="TABLE",
        help="Clear database records: articles | content | all",
    )

    args = parser.parse_args()

    # --clear-db mode: delete records and exit
    if args.clear_db:
        init_db()
        table = args.clear_db
        labels = {"articles": "artigos", "content": "conteúdo gerado", "all": "tudo"}
        confirm = input(f"Tem certeza que deseja apagar {labels[table]} do banco? [s/N] ").strip().lower()
        if confirm != "s":
            print("Operação cancelada.")
            return
        deleted = clear_db(table)
        print(f"Banco limpo: {deleted['articles']} artigos, {deleted['generated_content']} conteúdos removidos.")
        return

    # --status mode: just show DB state and exit
    if args.status:
        init_db()
        show_status()
        return

    validate_env()
    init_db()

    config = load_config(args.config)

    print(f"\n{'=' * 60}")
    print(f"  AI Content Engine | Mode: {args.mode.upper()} | Limit: {args.limit}")
    print(f"{'=' * 60}\n")

    # Collection
    feeds = config.get("feeds", [])
    max_age_hours = config.get("collection", {}).get("max_age_hours", 48)

    print(f"Collecting from {len(feeds)} feeds (last {max_age_hours}h)...")
    collected = collect_all_feeds(feeds, max_age_hours)
    print(f"Collected: {len(collected)} articles\n")

    # Filtering
    to_process = filter_articles(collected, config)
    print(f"After filter: {len(to_process)} articles | Processing top {min(len(to_process), args.limit)}\n")

    if args.dry_run:
        print("DRY RUN — articles that would be processed:\n")
        print(f"  {'#':<4} {'Score':>6}  {'Source':<22}  {'Title'}")
        print("  " + "-" * 80)
        for i, a in enumerate(to_process[: args.limit], 1):
            title = a.get("title", "")[:55]
            source = a.get("source_name", "")[:20]
            score = a.get("keyword_score", 0.0)
            print(f"  {i:<4} {score:>6.1f}  {source:<22}  {title}")
        print()
        return

    # Initialize AI client
    client = AIClient(config=config)

    # Initialize WordPress publisher if needed
    wp_publisher = None
    if args.mode == "review":
        try:
            wp_publisher = WordPressPublisher()
            logger.info("WordPress publisher ready.")
        except ValueError as exc:
            logger.error("WordPress publisher unavailable: %s", exc)
            print("[ERROR] Publishing mode requires valid WordPress credentials.", file=sys.stderr)
            sys.exit(2)

    # Process articles
    start_time = time.time()
    processed_count = 0
    run_had_errors = False
    articles_to_run = to_process[: args.limit]
    total = len(articles_to_run)

    for i, article in enumerate(articles_to_run, 1):
        title_preview = article.get("title", "")[:65]
        source = article.get("source_name", "")
        score = article.get("keyword_score", 0.0)
        print(f"[{i}/{total}] Processing: {title_preview}")
        print(f"        Source: {source} | Score: {score:.1f}")

        try:
            outcome = process_article(
                article=article,
                client=client,
                config=config,
                mode=args.mode,
                wp_publisher=wp_publisher,
            )
            if outcome == "processed":
                processed_count += 1
                print(f"        ✓ Done\n")
            elif outcome == "discarded":
                print(f"        ✗ Discarded (quality filter)\n")
            elif outcome == "review_required":
                run_had_errors = True
                print(f"        ! Draft created but needs manual WordPress review\n")
            else:
                run_had_errors = True
                print(f"        ✗ Failed (will retry on the next run)\n")

        except KeyboardInterrupt:
            print("\n\nInterrupted by user.")
            break
        except QuotaExceededError as exc:
            run_had_errors = True
            print(f"\n{'=' * 60}")
            print(f"  ✗ STOPPED — OpenAI quota exhausted")
            print(f"  {exc}")
            print(f"{'=' * 60}\n")
            break
        except Exception as exc:
            run_had_errors = True
            msg = str(exc)
            if len(msg) > 150:
                msg = msg[:150] + "..."
            logger.error("Unexpected error processing '%s': %s", title_preview, msg)
            print(f"        ✗ Error: {msg}\n")
            continue

    # Summary
    elapsed = time.time() - start_time
    print(f"{'=' * 60}")
    print(f"  Summary: {processed_count}/{total} articles processed")
    print(f"  Duration: {elapsed:.1f}s")
    output_destination = (
        "Supabase + WordPress"
        if os.environ.get("SAVE_LOCAL_OUTPUTS", "false").lower() not in {"1", "true", "yes"}
        else "Supabase + data/outputs/"
    )
    print(f"  Output: {output_destination}")
    print(f"{'=' * 60}\n")
    if run_had_errors:
        sys.exit(1)


if __name__ == "__main__":
    main()

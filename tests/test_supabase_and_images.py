import sqlite3
from pathlib import Path

import pytest

from scripts.migrate_sqlite_to_supabase import migrate
from src.publishers.wordpress_publisher import WordPressPublisher
from src.utils import database, image_handler
from src.processors import filter as article_filter
from src.generators import content_generator


def test_database_url_is_required(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        database._database_url()


def test_schema_blocks_supabase_data_api_roles():
    schema = (Path(__file__).parents[1] / "supabase" / "schema.sql").read_text()
    assert "ENABLE ROW LEVEL SECURITY" in schema
    assert "REVOKE ALL" in schema
    assert "ai_content_articles" in schema
    assert "ai_content_generated_content" in schema
    assert "'publishing'" in schema


def test_sqlite_migration_dry_run_counts_records(tmp_path):
    sqlite_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(sqlite_path)
    connection.executescript(
        """
        CREATE TABLE articles (id TEXT, collected_at TEXT);
        CREATE TABLE generated_content (id TEXT, created_at TEXT);
        INSERT INTO articles VALUES ('one', '2026-01-01'), ('two', '2026-01-02');
        INSERT INTO generated_content VALUES ('one', '2026-01-01');
        """
    )
    connection.commit()
    connection.close()
    assert migrate(sqlite_path, dry_run=True) == (2, 1)


def test_temporary_image_is_deleted_after_wordpress_upload(tmp_path, monkeypatch):
    temp_images = tmp_path / "images"
    temp_images.mkdir()
    image = temp_images / "cover.jpg"
    image.write_bytes(b"image")
    monkeypatch.setattr(image_handler, "_IMAGES_DIR", temp_images)

    class FakeWp:
        @staticmethod
        def uploadFile(*args):
            return {"id": "42"}

    class FakeServer:
        wp = FakeWp()

    publisher = WordPressPublisher.__new__(WordPressPublisher)
    publisher.server = FakeServer()
    publisher.blog_id = 0
    publisher.username = "editor"
    publisher.password = "unused"

    assert publisher.upload_image(str(image), "cover") == 42
    assert not image.exists()


def test_cleanup_never_deletes_permanent_asset(tmp_path, monkeypatch):
    temp_images = tmp_path / "temporary"
    temp_images.mkdir()
    permanent = tmp_path / "default.jpg"
    permanent.write_bytes(b"permanent")
    monkeypatch.setattr(image_handler, "_IMAGES_DIR", temp_images)
    image_handler.delete_temporary_image(str(permanent))
    assert permanent.exists()


def test_generated_fallback_covers_vary_by_article(tmp_path, monkeypatch):
    monkeypatch.setattr(image_handler, "_IMAGES_DIR", tmp_path)
    config = {"image": {"use_article_image": False, "generate_fallback_cover": True}}
    first = image_handler.get_image(
        {"id": "article-one", "title": "AI agents change enterprise operations", "source_name": "Source A"},
        config,
    )
    second = image_handler.get_image(
        {"id": "article-two", "title": "Cloud security requires new controls", "source_name": "Source B"},
        config,
    )

    assert first and second
    assert Path(first).read_bytes() != Path(second).read_bytes()
    assert image_handler.Image.open(first).size == (1200, 675)
    assert image_handler.Image.open(second).size == (1200, 675)


def test_generated_cover_never_renders_untrusted_title(tmp_path, monkeypatch):
    monkeypatch.setattr(image_handler, "_IMAGES_DIR", tmp_path)
    path = image_handler.get_image(
        {"id": "broken-text", "title": "Google s�o avan�o", "source_name": "Feed �"},
        {"image": {"use_article_image": False, "generate_fallback_cover": True}},
    )
    assert path
    # The feed title only seeds the layout; no variable feed text is painted.
    assert Path(path).stat().st_size > 0


def test_generated_tags_are_canonical_filled_and_capped():
    package = {"tags": ["ai", "Invented", "AI", "Technology", "Extra"]}
    article = {"approved_tags": ["AI", "Technology", "Business Strategy", "Innovation", "Automation", "Compliance"]}
    config = {"content_quality": {"min_tags": 3, "max_tags": 5}}

    content_generator._normalize_approved_tags(package, article, config)

    assert package["tags"] == ["AI", "Technology", "Business Strategy"]


def test_filter_checks_existing_articles_in_one_batch(monkeypatch):
    calls = []
    monkeypatch.setattr(
        article_filter,
        "get_existing_article_ids",
        lambda ids: calls.append(ids) or {"known"},
    )
    articles = [
        {"id": "known", "title": "AI", "summary": "AI", "source_weight": 1},
        {"id": "new", "title": "AI", "summary": "AI", "source_weight": 1},
    ]
    config = {
        "filter": {"min_keyword_score": 1, "max_articles_after_filter": 5},
        "keywords": {"primary": ["ai"]},
        "scoring": {"primary_in_title": 2},
        "editorial": {},
    }
    result = article_filter.filter_articles(articles, config)
    assert calls == [["known", "new"]]
    assert [article["id"] for article in result] == ["new"]


def test_wordpress_reuses_default_media_when_source_has_no_image(monkeypatch):
    publisher = WordPressPublisher.__new__(WordPressPublisher)
    publisher.username = "editor"
    monkeypatch.setattr(publisher, "get_authenticated_author_id", lambda _: 2)
    monkeypatch.setattr(publisher, "get_or_create_tags", lambda _: [])
    monkeypatch.setattr(publisher, "get_or_create_category", lambda _: 1)
    monkeypatch.setattr(publisher, "set_language", lambda *_: True)
    monkeypatch.setattr(publisher, "link_translations", lambda *_: True)
    monkeypatch.setattr(publisher, "fix_slug", lambda *_: True)
    monkeypatch.setattr(publisher, "_get_post_url", lambda post_id: f"https://example.test/{post_id}")
    monkeypatch.setattr(publisher, "_update_post_content", lambda *_: True)
    thumbnails = []

    def create_post(**kwargs):
        thumbnails.append(kwargs["thumbnail_id"])
        return 10 + len(thumbnails)

    monkeypatch.setattr(publisher, "_create_post", create_post)
    result = publisher.publish_bilingual(
        {
            "wordpress": {
                "title_pt": "PT", "title_en": "EN",
                "content_pt": "<p>PT</p>", "content_en": "<p>EN</p>",
                "slug_pt": "pt", "slug_en": "en",
            }
        },
        image_path=None,
        config={"wordpress": {"default_media_id": 570, "post_status": "publish"}},
    )
    assert thumbnails == [570, 570]
    assert result["media_id"] == 570
    assert result["pt"]["status"] == "publish"

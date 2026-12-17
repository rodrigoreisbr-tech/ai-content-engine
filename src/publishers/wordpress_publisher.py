import base64
import mimetypes
import os
import xmlrpc.client
from pathlib import Path

import bleach
import requests

from src.utils.logger import get_logger
from src.utils.image_handler import delete_temporary_image

logger = get_logger(__name__)

_ALLOWED_HTML_TAGS = {
    "a", "blockquote", "br", "code", "em", "h2", "h3", "hr", "li",
    "ol", "p", "pre", "strong", "ul",
}
_ALLOWED_HTML_ATTRIBUTES = {"a": ["href", "rel", "target", "title"]}
_ALLOWED_HTML_PROTOCOLS = {"http", "https", "mailto"}
_VALID_POST_STATUSES = {"draft", "pending", "private", "publish"}


class WordPressPublisher:
    """Publish bilingual draft posts to WordPress via XML-RPC + Polylang REST bridge."""

    def __init__(self):
        xmlrpc_url = os.environ.get("WP_XMLRPC_URL", "").strip()
        base_url = os.environ.get("WP_BASE_URL", "").strip()
        username = os.environ.get("WP_USERNAME", "").strip()
        password = os.environ.get("WP_APP_PASSWORD", "").strip()

        missing = []
        if not xmlrpc_url:
            missing.append("WP_XMLRPC_URL")
        if not base_url:
            missing.append("WP_BASE_URL")
        if not username:
            missing.append("WP_USERNAME")
        if not password:
            missing.append("WP_APP_PASSWORD")

        if missing:
            raise ValueError(
                f"WordPress publisher requires: {', '.join(missing)}. "
                f"Set them in your .env file to use --mode review."
            )

        # XML-RPC client for creating posts
        self.server = xmlrpc.client.ServerProxy(xmlrpc_url)
        self.blog_id = 0
        self.username = username
        self.password = password

        # REST API for Polylang bridge
        self.rest_base = base_url.rstrip("/") + "/wp-json/acas/v1"
        credentials = base64.b64encode(f"{username}:{password}".encode()).decode("utf-8")
        self.rest_headers = {
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "AIContentBot/1.0",
        }

        logger.debug("WordPressPublisher initialized — XML-RPC: %s | REST: %s", xmlrpc_url, self.rest_base)

    # ─── XML-RPC helpers ─────────────────────────────────────────────

    def _get_terms(self, taxonomy: str) -> list[dict]:
        try:
            return self.server.wp.getTerms(
                self.blog_id, self.username, self.password, taxonomy
            )
        except Exception as exc:
            logger.error("Failed to get terms for '%s': %s", taxonomy, exc)
            return []

    def get_authenticated_author_id(self, expected_username: str) -> int:
        """Return the authenticated WordPress user ID after validating its username."""
        try:
            profile = self.server.wp.getProfile(
                self.blog_id,
                self.username,
                self.password,
                ["user_id", "username", "display_name"],
            )
        except Exception as exc:
            raise ValueError(f"Unable to verify the WordPress publishing user: {exc}") from exc

        actual_username = str(profile.get("username", ""))
        if actual_username.casefold() != expected_username.casefold():
            raise ValueError(
                "WordPress publishing user does not match the configured author: "
                f"expected '{expected_username}', got '{actual_username or 'unknown'}'."
            )
        return int(profile["user_id"])

    def get_or_create_category(self, name: str) -> int | None:
        try:
            terms = self._get_terms("category")
            for term in terms:
                if term.get("name", "").lower() == name.lower():
                    return int(term["term_id"])

            new_term = self.server.wp.newTerm(
                self.blog_id, self.username, self.password,
                {"name": name, "taxonomy": "category"},
            )
            logger.debug("Created category '%s' with ID %s", name, new_term)
            return int(new_term)
        except Exception as exc:
            logger.error("Failed to get/create category '%s': %s", name, exc)
            return None

    def get_or_create_tags(self, names: list[str]) -> list[int]:
        existing = self._get_terms("post_tag")
        existing_map = {t["name"].lower(): int(t["term_id"]) for t in existing}

        tag_ids = []
        for name in names[:5]:
            try:
                if name.lower() in existing_map:
                    tag_ids.append(existing_map[name.lower()])
                else:
                    new_id = self.server.wp.newTerm(
                        self.blog_id, self.username, self.password,
                        {"name": name, "taxonomy": "post_tag"},
                    )
                    tag_ids.append(int(new_id))
                    logger.debug("Created tag '%s' with ID %s", name, new_id)
            except Exception as exc:
                logger.warning("Failed to get/create tag '%s': %s", name, exc)
        return tag_ids

    def upload_image(self, image_path: str, slug: str) -> int | None:
        try:
            path = Path(image_path)
            if not path.exists():
                logger.warning("Image file not found: %s", image_path)
                return None

            mime_type, _ = mimetypes.guess_type(str(path))
            if not mime_type:
                mime_type = "image/jpeg"

            filename = f"{slug}{path.suffix}"

            with open(path, "rb") as f:
                file_data = f.read()

            media = self.server.wp.uploadFile(
                self.blog_id, self.username, self.password,
                {
                    "name": filename,
                    "type": mime_type,
                    "bits": xmlrpc.client.Binary(file_data),
                    "overwrite": True,
                },
            )

            media_id = int(media.get("id", 0))
            logger.debug("Uploaded image, media ID: %d", media_id)
            return media_id if media_id else None
        except Exception as exc:
            logger.error("Failed to upload image %s: %s", image_path, exc)
            return None
        finally:
            delete_temporary_image(image_path)

    def _get_post_url(self, post_id: int) -> str:
        try:
            post = self.server.wp.getPost(
                self.blog_id, self.username, self.password, post_id, ["link"],
            )
            return post.get("link", "")
        except Exception:
            return ""

    # ─── Create single post via XML-RPC ──────────────────────────────

    def _create_post(
        self,
        title: str,
        content_html: str,
        excerpt: str,
        slug: str,
        category_ids: list[int],
        tag_ids: list[int],
        thumbnail_id: int | None,
        author_id: int,
        post_status: str,
        meta_description: str,
        focus_keyword: str,
        seo_config: dict,
    ) -> int | None:
        """Create a draft post via XML-RPC. Returns post_id or None."""
        try:
            terms = {}
            if category_ids:
                terms["category"] = category_ids
            if tag_ids:
                terms["post_tag"] = tag_ids

            sanitized_content = bleach.clean(
                content_html,
                tags=_ALLOWED_HTML_TAGS,
                attributes=_ALLOWED_HTML_ATTRIBUTES,
                protocols=_ALLOWED_HTML_PROTOCOLS,
                strip=True,
                strip_comments=False,
            )
            sanitized_title = bleach.clean(title, tags=set(), strip=True).strip()
            sanitized_excerpt = bleach.clean(excerpt, tags=set(), strip=True).strip()

            post_data = {
                "post_type": "post",
                "post_status": post_status,
                "post_title": sanitized_title,
                "post_content": sanitized_content,
                "post_excerpt": sanitized_excerpt,
                "post_name": slug,
                "post_author": str(author_id),
                "comment_status": "closed",
                "ping_status": "closed",
                "terms": terms,
            }

            if thumbnail_id:
                post_data["post_thumbnail"] = thumbnail_id

            meta_description_key = seo_config.get("meta_description_key", "").strip()
            focus_keyword_key = seo_config.get("focus_keyword_key", "").strip()
            custom_fields = []
            if meta_description_key and meta_description:
                custom_fields.append({"key": meta_description_key, "value": meta_description})
            if focus_keyword_key and focus_keyword:
                custom_fields.append({"key": focus_keyword_key, "value": focus_keyword})
            if custom_fields:
                post_data["custom_fields"] = custom_fields

            post_id = self.server.wp.newPost(
                self.blog_id, self.username, self.password, post_data,
            )
            return int(post_id)
        except Exception as exc:
            logger.error("Failed to create post '%s': %s", title[:50], exc)
            return None

    # ─── Polylang REST bridge ────────────────────────────────────────

    def set_language(self, post_id: int, lang: str) -> bool:
        """Set the language of a post via Polylang bridge."""
        try:
            resp = requests.post(
                f"{self.rest_base}/set-language",
                headers=self.rest_headers,
                json={"post_id": post_id, "lang": lang},
                timeout=15,
            )
            resp.raise_for_status()
            result = resp.json()
            success = result.get("success", False)
            if success:
                logger.debug("Set language '%s' on post %d", lang, post_id)
            else:
                logger.warning("set-language returned: %s", result)
            return success
        except Exception as exc:
            logger.error("Failed to set language '%s' on post %d: %s", lang, post_id, exc)
            return False

    def link_translations(self, pt_id: int, en_id: int) -> bool:
        """Link PT and EN posts as translations via Polylang bridge."""
        try:
            resp = requests.post(
                f"{self.rest_base}/link-translations",
                headers=self.rest_headers,
                json={"pt_id": pt_id, "en_id": en_id},
                timeout=15,
            )
            resp.raise_for_status()
            result = resp.json()
            success = result.get("success", False)
            if success:
                logger.info("Linked translations: PT=%d ↔ EN=%d", pt_id, en_id)
            else:
                logger.warning("link-translations returned: %s", result)
            return success
        except Exception as exc:
            logger.error("Failed to link translations PT=%d EN=%d: %s", pt_id, en_id, exc)
            return False

    def fix_slug(self, post_id: int, slug: str) -> bool:
        """Set the final language-aware slug through the Polylang REST bridge."""
        try:
            resp = requests.post(
                f"{self.rest_base}/fix-slug",
                headers=self.rest_headers,
                json={"post_id": post_id, "slug": slug},
                timeout=15,
            )
            resp.raise_for_status()
            result = resp.json()
            success = result.get("success", False)
            if not success:
                logger.warning("fix-slug returned: %s", result)
            return success
        except Exception as exc:
            logger.error("Failed to set slug '%s' on post %d: %s", slug, post_id, exc)
            return False

    # ─── Update post content (to add cross-link) ────────────────────

    def _update_post_content(self, post_id: int, new_content: str) -> bool:
        """Update the content of an existing post via XML-RPC."""
        try:
            sanitized_content = bleach.clean(
                new_content,
                tags=_ALLOWED_HTML_TAGS,
                attributes=_ALLOWED_HTML_ATTRIBUTES,
                protocols=_ALLOWED_HTML_PROTOCOLS,
                strip=True,
                strip_comments=False,
            )
            success = self.server.wp.editPost(
                self.blog_id, self.username, self.password,
                post_id, {"post_content": sanitized_content},
            )
            return bool(success)
        except Exception as exc:
            logger.error("Failed to update post %d content: %s", post_id, exc)
            return False

    # ─── Main bilingual publish method ───────────────────────────────

    def publish_bilingual(
        self,
        content_package: dict,
        image_path: str | None,
        config: dict,
    ) -> dict:
        """
        Publish PT and EN posts, link them as translations via Polylang.

        Flow:
        1. Upload image (shared between both posts)
        2. Create PT post
        3. Create EN post
        4. Set languages via Polylang bridge
        5. Link as translations
        6. Add cross-links to each post

        Returns dict with pt and en results.
        """
        wp_config = config.get("wordpress", {})
        expected_author_username = wp_config.get("default_author_username", self.username)
        author_id = self.get_authenticated_author_id(expected_author_username)
        category_pt_name = wp_config.get("default_category_pt", "Inteligência Artificial")
        category_en_name = wp_config.get("default_category_en", "Artificial Intelligence")
        post_status = str(wp_config.get("post_status", "draft")).lower()
        if post_status not in _VALID_POST_STATUSES:
            logger.warning("Invalid WordPress post status '%s'; using draft", post_status)
            post_status = "draft"
        seo_config = wp_config.get("seo", {})

        wp = content_package.get("wordpress", {})
        tags_pt = wp.get("tags_pt", wp.get("tags", []))
        tags_en = wp.get("tags_en", tags_pt)
        slug_pt = wp.get("slug_pt", wp.get("slug", ""))
        slug_en = wp.get("slug_en", slug_pt)
        temporary_slug_en = slug_en
        if slug_en == slug_pt:
            temporary_slug_en = f"{slug_en[:57]}-en"

        result = {
            "pt": None,
            "en": None,
            "media_id": None,
            "linked": False,
            "cross_links": False,
            "slug_synced": False,
        }

        # ── Resolve language-specific tags ─────────────────────────
        tag_ids_pt = self.get_or_create_tags(tags_pt)
        tag_ids_en = self.get_or_create_tags(tags_en)

        # ── Upload image once (shared) ─────────────────────────────
        thumbnail_id = int(wp_config.get("default_media_id", 0) or 0) or None
        result["media_id"] = thumbnail_id
        if image_path:
            slug = slug_pt or "article"
            thumbnail_id = self.upload_image(image_path, slug)
            if thumbnail_id:
                result["media_id"] = thumbnail_id

        # ── Create PT post ─────────────────────────────────────────
        cat_pt_id = self.get_or_create_category(category_pt_name)
        category_ids_pt = [cat_pt_id] if cat_pt_id else []

        pt_id = self._create_post(
            title=wp.get("title_pt", ""),
            content_html=wp.get("content_pt", ""),
            excerpt=wp.get("excerpt_pt", ""),
            slug=slug_pt,
            category_ids=category_ids_pt,
            tag_ids=tag_ids_pt,
            thumbnail_id=thumbnail_id,
            author_id=author_id,
            post_status=post_status,
            meta_description=wp.get("meta_description_pt", ""),
            focus_keyword=wp.get("focus_keyword_pt", wp.get("focus_keyword", "")),
            seo_config=seo_config,
        )

        if pt_id:
            pt_url = self._get_post_url(pt_id)
            result["pt"] = {"post_id": pt_id, "url": pt_url, "status": post_status}
            logger.info("PT post created — ID: %d, status: %s, URL: %s", pt_id, post_status, pt_url)
        else:
            logger.error("Failed to create PT post. Aborting EN post.")
            return result

        # ── Create EN post ─────────────────────────────────────────
        cat_en_id = self.get_or_create_category(category_en_name)
        category_ids_en = [cat_en_id] if cat_en_id else []

        en_id = self._create_post(
            title=wp.get("title_en", ""),
            content_html=wp.get("content_en", ""),
            excerpt=wp.get("excerpt_en", ""),
            slug=temporary_slug_en,
            category_ids=category_ids_en,
            tag_ids=tag_ids_en,
            thumbnail_id=thumbnail_id,
            author_id=author_id,
            post_status=post_status,
            meta_description=wp.get("meta_description_en", ""),
            focus_keyword=wp.get("focus_keyword_en", wp.get("focus_keyword", "")),
            seo_config=seo_config,
        )

        if en_id:
            en_url = self._get_post_url(en_id)
            result["en"] = {"post_id": en_id, "url": en_url, "status": post_status}
            logger.info("EN post created — ID: %d, status: %s, URL: %s", en_id, post_status, en_url)
        else:
            logger.warning("Failed to create EN post. PT post exists but won't be linked.")
            return result

        # ── Set languages and link translations via Polylang ───────
        self.set_language(pt_id, "pt")
        self.set_language(en_id, "en")
        linked = self.link_translations(pt_id, en_id)
        result["linked"] = linked

        if not linked:
            logger.warning(
                "Posts created but Polylang linking failed. "
                "You can link them manually in wp-admin. PT=%d, EN=%d",
                pt_id, en_id,
            )

        if linked:
            pt_slug_synced = self.fix_slug(pt_id, slug_pt)
            en_slug_synced = self.fix_slug(en_id, slug_en)
            result["slug_synced"] = pt_slug_synced and en_slug_synced

        # ── Add cross-links to each post ───────────────────────────
        pt_url = self._get_post_url(pt_id)
        en_url = self._get_post_url(en_id)
        pt_content = wp.get("content_pt", "")
        en_content = wp.get("content_en", "")

        cross_link_pt = (
            f'\n<hr>\n<p><em>Read this article in English: '
            f'<a href="{en_url}">English version</a></em></p>'
        )
        cross_link_en = (
            f'\n<hr>\n<p><em>Leia este artigo em Português: '
            f'<a href="{pt_url}">Versão em Português</a></em></p>'
        )

        result["cross_links"] = (
            self._update_post_content(pt_id, pt_content + cross_link_pt)
            and self._update_post_content(en_id, en_content + cross_link_en)
        )
        if result["cross_links"]:
            logger.debug("Cross-links added to both posts.")
        else:
            logger.warning("One or both cross-links could not be added.")

        return result

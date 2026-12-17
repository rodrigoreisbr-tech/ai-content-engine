"""Replace featured media for existing bilingual post pairs with safe editorial covers."""

import argparse

from src.publishers.wordpress_publisher import WordPressPublisher
from src.utils.image_handler import get_image


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pair",
        nargs=4,
        action="append",
        metavar=("PT_ID", "EN_ID", "ARTICLE_ID", "TOPIC_TEXT"),
        required=True,
    )
    args = parser.parse_args()
    publisher = WordPressPublisher()

    for pt_id, en_id, article_id, topic_text in args.pair:
        image_path = get_image(
            {"id": article_id, "title": topic_text, "summary": topic_text},
            {"image": {"use_article_image": False, "generate_fallback_cover": True}},
        )
        if not image_path:
            raise RuntimeError(f"Could not generate cover for {article_id}")
        media_id = publisher.upload_image(image_path, f"editorial-{article_id}")
        if not media_id:
            raise RuntimeError(f"Could not upload cover for {article_id}")

        for post_id in (int(pt_id), int(en_id)):
            success = publisher.server.wp.editPost(
                publisher.blog_id,
                publisher.username,
                publisher.password,
                post_id,
                {"post_thumbnail": media_id},
            )
            if not success:
                raise RuntimeError(f"Could not update featured media for post {post_id}")
        print(f"{pt_id}/{en_id}: media {media_id}")


if __name__ == "__main__":
    main()

"""Upload a square PNG and configure it as the WordPress Site Icon."""

import argparse
import os

import requests

from src.publishers.wordpress_publisher import WordPressPublisher


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image_path", nargs="?")
    parser.add_argument("--media-id", type=int)
    args = parser.parse_args()

    publisher = WordPressPublisher()
    media_id = args.media_id
    if media_id is None:
        if not args.image_path:
            parser.error("image_path is required unless --media-id is supplied")
        media_id = publisher.upload_image(args.image_path, "site-icon")
        if not media_id:
            raise RuntimeError("WordPress media upload failed")

    base_url = os.environ["WP_BASE_URL"].rstrip("/")
    response = requests.post(
        f"{base_url}/wp-json/wp/v2/settings",
        headers=publisher.rest_headers,
        json={"site_icon": media_id},
        timeout=30,
    )
    if response.ok:
        settings = response.json()
        persisted = int(settings.get("site_icon", 0) or 0)
    else:
        publisher.server.wp.setOptions(
            publisher.blog_id,
            publisher.username,
            publisher.password,
            {"site_icon": {"value": str(media_id)}},
        )
        options = publisher.server.wp.getOptions(
            publisher.blog_id,
            publisher.username,
            publisher.password,
            ["site_icon"],
        )
        persisted = int(options.get("site_icon", {}).get("value", 0) or 0)

    if persisted != media_id:
        raise RuntimeError("WordPress did not persist the uploaded media as site_icon")

    print(f"site_icon={media_id}")


if __name__ == "__main__":
    main()

import ipaddress
import hashlib
import os
from pathlib import Path
import random
import socket
import tempfile
from urllib.parse import urljoin, urlparse

import requests
from PIL import Image, ImageDraw, ImageFont

from src.utils.logger import get_logger

logger = get_logger(__name__)

_IMAGES_DIR = Path(
    os.environ.get(
        "TEMP_IMAGE_DIR",
        str(Path(tempfile.gettempdir()) / "ai-content-mvp-images"),
    )
)
_HEADERS = {"User-Agent": "AIContentBot/1.0"}
_TIMEOUT = 15
_MAX_REDIRECTS = 3
_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024

_COVER_PALETTES = (
    ("#071A2B", "#0F6B78", "#50E3C2"),
    ("#16122B", "#633A82", "#F39C6B"),
    ("#101820", "#1F5C99", "#F4D35E"),
    ("#201218", "#9B2C5D", "#FFB86B"),
    ("#071C16", "#23856D", "#A7F3D0"),
    ("#17130B", "#9A6A12", "#FFE08A"),
)

_TOPIC_KEYWORDS = (
    ("CYBERSECURITY", ("security", "cyber", "ransomware", "breach", "vulnerability", "segurança", "ciber")),
    ("AI & AUTOMATION", ("artificial intelligence", " ai ", "openai", "anthropic", "agent", "automation", "inteligência artificial", "automação")),
    ("CLOUD & DATA", ("cloud", "data", "database", "kubernetes", "infrastructure", "dados", "nuvem")),
    ("SOFTWARE", ("software", "developer", "coding", "github", "api", "programming")),
)


def delete_temporary_image(image_path: str | None) -> None:
    """Delete an image only when it belongs to this process's temporary area."""
    if not image_path:
        return
    try:
        candidate = Path(image_path).resolve()
        temp_root = _IMAGES_DIR.resolve()
        if candidate.is_relative_to(temp_root):
            candidate.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Failed to delete temporary image %s: %s", image_path, exc)


def cleanup_temp_images() -> None:
    """Remove stale temporary images without touching permanent assets."""
    if not _IMAGES_DIR.exists():
        return
    for candidate in _IMAGES_DIR.iterdir():
        if candidate.is_file():
            delete_temporary_image(str(candidate))
    try:
        _IMAGES_DIR.rmdir()
    except OSError:
        pass


def get_image(article: dict, config: dict) -> str | None:
    """
    Attempt to obtain an image for the article.

    Strategy:
    1. If article has image_url and config.image.use_article_image is True, try downloading it.
    2. If download fails or no URL, generate a deterministic editorial cover for the article.
    3. If generation is disabled, check for a configured default image.
    """
    image_config = config.get("image", {})
    use_article_image = image_config.get("use_article_image", True)
    generate_fallback_cover = image_config.get("generate_fallback_cover", True)
    default_image_path = image_config.get("default_image_path", "assets/default_ai_cover.png")

    if use_article_image:
        image_url = article.get("image_url")
        if image_url:
            downloaded = _download_image(image_url, article["id"])
            if downloaded:
                return downloaded
            else:
                logger.debug("Image download failed for article %s, falling back.", article["id"])

    if generate_fallback_cover:
        generated = _generate_editorial_cover(article)
        if generated:
            return generated

    if default_image_path and Path(default_image_path).exists():
        return default_image_path

    return None


def _topic_label(article: dict) -> str:
    haystack = f" {article.get('title', '')} {article.get('summary', '')} ".casefold()
    for label, keywords in _TOPIC_KEYWORDS:
        if any(keyword in haystack for keyword in keywords):
            return label
    return "TECH & BUSINESS"


def _load_font(size: int, bold: bool = False):
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default(size=size)


def _generate_editorial_cover(article: dict) -> str | None:
    """Create a crop-safe editorial JPEG without rendering untrusted feed text."""
    article_id = str(article.get("id", "article"))
    title = str(article.get("title", "Technology and business"))
    seed = int(hashlib.sha256(f"{article_id}:{title}".encode()).hexdigest()[:16], 16)
    rng = random.Random(seed)
    background, secondary, accent = _COVER_PALETTES[seed % len(_COVER_PALETTES)]
    output_path = _IMAGES_DIR / f"{article_id}-editorial.jpg"
    _IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    try:
        image = Image.new("RGB", (1200, 675), background)
        draw = ImageDraw.Draw(image, "RGBA")

        # Keep decoration away from the central text-safe area. WordPress cards
        # may crop either side of this 16:9 image with object-cover.
        layout = seed % 3
        for index in range(8):
            x = rng.choice((rng.randint(-100, 170), rng.randint(930, 1300)))
            y = rng.randint(-80, 675)
            radius = rng.randint(45, 180)
            color = secondary if index % 2 == 0 else accent
            alpha = rng.randint(35, 100)
            if layout == 0:
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color + f"{alpha:02x}")
            elif layout == 1:
                draw.rounded_rectangle((x - radius, y - radius, x + radius, y + radius), radius=28, fill=color + f"{alpha:02x}")
            else:
                draw.line((x - radius, y + radius, x + radius, y - radius), fill=color + f"{alpha:02x}", width=rng.randint(14, 38))

        draw.rectangle((0, 0, 18, 675), fill=accent)
        topic = _topic_label(article)
        draw.text((220, 215), "EDITORIAL", font=_load_font(22, bold=True), fill=accent)
        draw.text((220, 270), topic, font=_load_font(54, bold=True), fill="#FFFFFF")
        draw.text((220, 350), "INSIGHTS FOR BUSINESS", font=_load_font(24), fill="#FFFFFFCC")
        draw.line((220, 410, 620, 410), fill=accent, width=6)
        draw.text((220, 535), os.environ.get("COVER_BRAND", "AI CONTENT ENGINE").upper(), font=_load_font(20, bold=True), fill="#FFFFFFCC")

        image.save(output_path, format="JPEG", quality=90, optimize=True)
        logger.info("Generated unique editorial cover for article %s", article_id)
        return str(output_path)
    except (OSError, ValueError) as exc:
        logger.warning("Failed to generate editorial cover for article %s: %s", article_id, exc)
        output_path.unlink(missing_ok=True)
        return None


def _is_safe_image_url(url: str) -> bool:
    """Reject non-HTTP URLs and hosts that resolve to private addresses."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False

    try:
        addresses = socket.getaddrinfo(parsed.hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False

    for address in addresses:
        ip_address = ipaddress.ip_address(address[4][0])
        if not ip_address.is_global:
            return False
    return True


def _download_image(url: str, article_id: str) -> str | None:
    """
    Download an image from `url` into the temporary image directory.

    Returns the local file path on success, None otherwise.
    """
    _IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    if not _is_safe_image_url(url):
        logger.warning("Blocked unsafe image URL for article %s", article_id)
        return None

    # Detect extension from URL path
    parsed = urlparse(url)
    url_path = parsed.path.lower()
    ext = "jpg"
    for candidate in ("png", "jpg", "jpeg", "gif", "webp"):
        if url_path.endswith(f".{candidate}"):
            ext = candidate
            break

    output_path = _IMAGES_DIR / f"{article_id}.{ext}"

    if output_path.exists():
        logger.debug("Image already cached at %s", output_path)
        return str(output_path)

    try:
        current_url = url
        response = None
        for _ in range(_MAX_REDIRECTS + 1):
            if not _is_safe_image_url(current_url):
                logger.warning("Blocked unsafe image redirect for article %s", article_id)
                return None
            response = requests.get(
                current_url,
                headers=_HEADERS,
                timeout=_TIMEOUT,
                stream=True,
                allow_redirects=False,
            )
            if not response.is_redirect:
                break
            location = response.headers.get("location")
            response.close()
            if not location:
                return None
            current_url = urljoin(current_url, location)
        else:
            logger.warning("Too many image redirects for article %s", article_id)
            return None

        if response is None:
            return None
        response.raise_for_status()

        content_type = response.headers.get("content-type", "")
        if not content_type.startswith("image/"):
            logger.debug("URL %s returned non-image content-type: %s", url, content_type)
            response.close()
            return None

        content_length = response.headers.get("content-length")
        if content_length:
            try:
                is_too_large = int(content_length) > _MAX_DOWNLOAD_BYTES
            except ValueError:
                is_too_large = False
            if is_too_large:
                logger.warning("Image exceeds %d-byte download limit: %s", _MAX_DOWNLOAD_BYTES, url)
                response.close()
                return None

        # Refine extension from content-type if we couldn't get it from URL
        if ext == "jpg" and "png" in content_type:
            ext = "png"
            output_path = _IMAGES_DIR / f"{article_id}.{ext}"
        elif ext == "jpg" and "webp" in content_type:
            ext = "webp"
            output_path = _IMAGES_DIR / f"{article_id}.{ext}"
        elif ext == "jpg" and "gif" in content_type:
            ext = "gif"
            output_path = _IMAGES_DIR / f"{article_id}.{ext}"

        downloaded_bytes = 0
        download_too_large = False
        with open(output_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                downloaded_bytes += len(chunk)
                if downloaded_bytes > _MAX_DOWNLOAD_BYTES:
                    download_too_large = True
                    break
                f.write(chunk)

        response.close()
        if download_too_large:
            output_path.unlink(missing_ok=True)
            logger.warning("Image exceeds %d-byte download limit: %s", _MAX_DOWNLOAD_BYTES, url)
            return None

        logger.debug("Downloaded image to %s", output_path)
        return str(output_path)

    except requests.RequestException as exc:
        logger.debug("Failed to download image from %s: %s", url, exc)
        return None
    except OSError as exc:
        logger.warning("Failed to write image file %s: %s", output_path, exc)
        return None

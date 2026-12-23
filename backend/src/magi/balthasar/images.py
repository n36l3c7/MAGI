"""What each kind of provider accepts as an image, and what an image costs in tokens.

Read from the providers' documentation in December 2026. Sizes are of the file itself:
requests carry it in base64, a third longer. Token counts are upper bounds: where a
provider scales an image down, or counts differently per model, the higher figure is used,
so a request never exceeds the budget it was planned for.

- Claude: at most 10 MB in base64 and 8000 px per side; 3000 px once a request holds more
  than 20 images; 100 images per request on the smallest models; one token per 28 px
  square, at most 4784 (models that read high resolution).
- Gemini on Vertex AI: no GIF; 30 MB inline where a project was not moved to the new limit;
  1120 tokens per image at the default resolution.
- OpenAI: 30,000 squares of 32 px per image. The adapter asks for ``detail: high``, which
  bounds what an image costs. Animated GIF files are refused by the provider itself.
- Servers compatible with OpenAI state no limits: OpenAI's are used, with a smaller file.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

PNG = "image/png"
JPEG = "image/jpeg"
GIF = "image/gif"
WEBP = "image/webp"

# Images of one request, all together: they are held in memory while it is sent.
MAX_REQUEST_BYTES = 40 * 1000 * 1000

TYPE_UNSUPPORTED = "type_unsupported"
FILE_TOO_LARGE = "file_too_large"
DIMENSIONS_TOO_LARGE = "dimensions_too_large"
TOO_MANY = "too_many"


@dataclass(frozen=True, slots=True)
class ImageLimits:
    media_types: frozenset[str]
    max_bytes: int
    # Pixels per side; None: not limited by side.
    max_side: int | None
    max_images: int
    # Above ``many`` images in a request each is limited to ``many_side`` pixels per side.
    many: int | None = None
    many_side: int | None = None
    # Squares of 32 pixels.
    max_patches: int | None = None
    animated_gif: bool = True


_ALL = frozenset({PNG, JPEG, GIF, WEBP})
LIMITS: dict[str, ImageLimits] = {
    "claude": ImageLimits(_ALL, 7_500_000, 8000, 100, many=20, many_side=3000),
    "gemini": ImageLimits(frozenset({PNG, JPEG, WEBP}), 30_000_000, None, 900),
    "openai": ImageLimits(_ALL, 30_000_000, 65_535, 1500, max_patches=30_000, animated_gif=False),
    "openai_compatible": ImageLimits(_ALL, 20_000_000, 65_535, 1500, max_patches=30_000),
}
_DEFAULT = LIMITS["openai_compatible"]


@dataclass(frozen=True, slots=True)
class ImageFacts:
    media_type: str
    size: int
    width: int
    height: int
    # A GIF with more than one picture (looked for only where the provider minds).
    animated: bool = False


def limits_of(kind: str) -> ImageLimits:
    return LIMITS.get(kind, _DEFAULT)


def _patches(image: ImageFacts, side: int) -> int:
    return math.ceil(image.width / side) * math.ceil(image.height / side)


def problem(kind: str, image: ImageFacts, count: int = 1) -> str | None:
    """Why the provider would refuse the image in a request with ``count`` images."""
    limits = limits_of(kind)
    if image.media_type not in limits.media_types or (image.animated and not limits.animated_gif):
        return TYPE_UNSUPPORTED
    if image.size > limits.max_bytes:
        return FILE_TOO_LARGE
    longest = max(image.width, image.height)
    if limits.max_side is not None and longest > limits.max_side:
        return DIMENSIONS_TOO_LARGE
    if limits.max_patches is not None and _patches(image, 32) > limits.max_patches:
        return DIMENSIONS_TOO_LARGE
    if limits.many is not None and limits.many_side is not None:
        if count > limits.many and longest > limits.many_side:
            return DIMENSIONS_TOO_LARGE
    return None


def most_images(kind: str, images: Sequence[ImageFacts]) -> int:
    """How many images a request that holds ``images`` may have in all: where larger
    requests take only smaller images, one of these may be too large for them."""
    limits = limits_of(kind)
    if limits.many is None or limits.many_side is None or len(images) > limits.many:
        return limits.max_images
    large = any(max(i.width, i.height) > limits.many_side for i in images)
    return limits.many if large else limits.max_images


def fits_request(kind: str, images: Sequence[ImageFacts]) -> bool:
    """Whether a request may hold them all, by number and by size."""
    return (
        len(images) <= limits_of(kind).max_images
        and sum(i.size for i in images) <= MAX_REQUEST_BYTES
    )


# OpenAI models that count 512 px tiles: prefix -> (tokens of an image, tokens of a tile).
_TILES = (
    ("gpt-4o-mini", 2833, 5667),
    ("gpt-4o", 85, 170),
    ("gpt-4.1", 85, 170),
    ("gpt-5.1", 70, 140),
)
# Models that count 32 px squares: prefix -> (tokens per square, squares at most).
_PATCHES = (
    ("gpt-4.1-mini", 1.62, 6144),
    ("gpt-4.1-nano", 2.46, 6144),
    ("o4-mini", 1.72, 6144),
    ("gpt-5-nano", 1.5, 6144),
    ("gpt-5.2", 1.2, 6144),
    ("gpt-5.4", 1.2, 2500),
    ("gpt-5.5", 1.2, 2500),
    ("gpt-5.6", 1.2, 2500),
    ("gpt-6", 1.2, 2500),
)
_UNKNOWN_MODEL = (1.72, 6144)


def _openai_tokens(model: str, image: ImageFacts) -> int:
    name = model.lower()
    for prefix, rate, most in _PATCHES:
        if name.startswith(prefix):
            return math.ceil(min(_patches(image, 32), most) * rate)
    for prefix, base, tile in _TILES:
        if name.startswith(prefix):
            scale = min(1.0, 2048 / max(image.width, image.height))
            scale = min(scale, 768 / min(image.width, image.height))
            width, height = image.width * scale, image.height * scale
            return base + tile * math.ceil(width / 512) * math.ceil(height / 512)
    rate, most = _UNKNOWN_MODEL
    return math.ceil(min(_patches(image, 32), most) * rate)


def tokens(kind: str, model: str, image: ImageFacts) -> int:
    """At most what the image costs."""
    if kind == "claude":
        return min(_patches(image, 28), 4784)
    if kind == "gemini":
        return 1120
    return _openai_tokens(model, image)

"""Responsive image versions (roadmap 4.1), with Pillow and the existing storage.

Uploaded images (projects, properties, galleries, progress images, floor
plans) get resized WebP copies about 400, 800, 1200 and 1600 px wide, never
wider than the original. They are written next to the media files under
``resized/``, e.g. ``projects/pool.jpg`` -> ``resized/projects/pool_jpg-800w.webp``.
Originals are never modified or deleted.

- On upload (pre_save): images whose longest side exceeds MAX_UPLOAD_SIDE are
  scaled down and re-encoded before they are stored. Only new uploads.
- After save (on commit): the WebP copies are created if missing.
- ``manage.py generate_image_variants`` does the same for existing images.
- Templates use ``{% img %}`` (templatetags/developments_extras.py), which only
  lists copies that actually exist, so a page never points at a missing file.

Static theme images use the same naming under ``static/images/optimised/``,
created by ``manage.py optimise_static_images`` and listed in a manifest.
"""

import hashlib
import io
import json
import logging
import os
from functools import lru_cache
from pathlib import PurePosixPath

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models.signals import post_save
from django.db.models.signals import pre_save
from PIL import Image
from PIL import ImageOps

logger = logging.getLogger(__name__)

WIDTHS = (400, 800, 1200, 1600)
MAX_UPLOAD_SIDE = 2400
WEBP_QUALITY = 80
JPEG_QUALITY = 85

MEDIA_VARIANT_ROOT = "resized"
STATIC_VARIANT_ROOT = "images/optimised"
STATIC_MANIFEST = f"{STATIC_VARIANT_ROOT}/manifest.json"

# Every uploaded image field on the site: "app_label.Model": (field, ...).
IMAGE_FIELDS = {
    "developments.Project": ("main_image",),
    "developments.ProjectImage": ("image",),
    "developments.ProgressUpdate": ("image",),
    "developments.Property": ("main_image", "floor_plan"),
    "developments.PropertyImage": ("image",),
}

# Image info is cached: for good once every copy exists (names never change
# for a stored file), briefly while copies are still missing.
CACHE_COMPLETE = 60 * 60 * 24 * 30
CACHE_INCOMPLETE = 60


def target_widths(width):
    """Widths of the copies for an image `width` px wide."""
    return sorted({min(w, width) for w in WIDTHS})


def variant_name(name, width, root=MEDIA_VARIANT_ROOT):
    """'projects/pool.jpg', 800 -> 'resized/projects/pool_jpg-800w.webp'.
    The original extension is kept in the name so pool.jpg and pool.png
    never share copies."""
    path = PurePosixPath(name)
    if root == STATIC_VARIANT_ROOT and path.parts[0] == "images":
        # 'images/hero/x.jpg' -> 'images/optimised/hero/x_jpg-800w.webp'
        path = PurePosixPath(*path.parts[1:])
    stem = path.name.replace(".", "_")
    return str(PurePosixPath(root) / path.parent / f"{stem}-{width}w.webp")


def upright_size(image):
    """(width, height) as displayed, i.e. after the EXIF orientation."""
    width, height = image.size
    if image.getexif().get(0x0112) in (5, 6, 7, 8):  # rotated 90 / 270 degrees
        return height, width
    return width, height


def encode_webp(image, width):
    """WebP bytes of `image` (already upright) scaled to `width`."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        image = image.convert("RGBA")
    else:
        image = image.convert("RGB")
    if width != image.width:
        height = round(image.height * width / image.width)
        image = image.resize((width, height), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=WEBP_QUALITY, method=5)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Uploaded (media) images
# ---------------------------------------------------------------------------
def generate_variants(name, *, storage=None, force=False):
    """Create the missing WebP copies of stored image `name`.

    Returns the number of copies written. With force=True existing copies are
    rewritten (only files under resized/, never the original).
    """
    storage = storage or default_storage
    with storage.open(name, "rb") as fh:
        image = Image.open(fh)
        width, _ = upright_size(image)
        todo = [
            w for w in target_widths(width)
            if force or not storage.exists(variant_name(name, w))
        ]
        if todo:
            image = ImageOps.exif_transpose(image)
            image.load()
    for w in todo:
        target = variant_name(name, w)
        data = encode_webp(image, w)
        if storage.exists(target):
            storage.delete(target)
        storage.save(target, ContentFile(data))
    cache.delete(_cache_key(name))
    return len(todo)


def generate_variants_safely(name, *, social=False):
    """generate_variants() (and the social-share JPEG) after a save: never raises."""
    try:
        generate_variants(name)
        if social:
            generate_social_image(name)
    except Exception:
        logger.exception("Could not create resized copies of %s", name)


def media_image_info(name):
    """{'width', 'height', 'widths'} for stored image `name`; 'widths' lists
    the copies that exist. Cached (see CACHE_COMPLETE / CACHE_INCOMPLETE)."""
    key = _cache_key(name)
    info = cache.get(key)
    if info is None:
        info = _read_media_info(name)
        complete = bool(info["width"]) and len(info["widths"]) == len(target_widths(info["width"]))
        cache.set(key, info, CACHE_COMPLETE if complete else CACHE_INCOMPLETE)
    return info


def _read_media_info(name):
    try:
        with default_storage.open(name, "rb") as fh:
            width, height = upright_size(Image.open(fh))
    except Exception:
        return {"width": None, "height": None, "widths": []}
    widths = [
        w for w in target_widths(width)
        if default_storage.exists(variant_name(name, w))
    ]
    return {"width": width, "height": height, "widths": widths}


def _cache_key(name):
    return "img-info:v1:" + hashlib.md5(name.encode()).hexdigest()  # noqa: S324 (cache key, not security)


# ---------------------------------------------------------------------------
# Upload size cap
# ---------------------------------------------------------------------------
def cap_upload(instance, field_name):
    """Scale a *new* upload down to MAX_UPLOAD_SIDE (longest side) and
    re-encode it in its own format. Stored files are never touched."""
    field_file = getattr(instance, field_name)
    if not field_file or getattr(field_file, "_committed", True):
        return
    try:
        field_file.seek(0)
        image = Image.open(field_file)
        fmt = image.format
        if max(upright_size(image)) <= MAX_UPLOAD_SIDE or fmt not in ("JPEG", "MPO", "PNG", "WEBP"):
            return
        image = ImageOps.exif_transpose(image)
        image.thumbnail((MAX_UPLOAD_SIDE, MAX_UPLOAD_SIDE), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        if fmt == "PNG":
            image.save(buffer, "PNG", optimize=True)
        elif fmt == "WEBP":
            image.save(buffer, "WEBP", quality=JPEG_QUALITY)
        else:
            image.convert("RGB").save(buffer, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
        setattr(instance, field_name, ContentFile(buffer.getvalue(), name=os.path.basename(field_file.name)))
    except Exception:
        logger.exception("Could not resize upload %s; storing it unchanged", field_file.name)
    finally:
        try:
            field_file.seek(0)
        except Exception:  # noqa: S110 (replaced or closed file)
            pass


def _cap_uploads(sender, instance, **kwargs):
    for field_name in IMAGE_FIELDS[sender._meta.label]:
        cap_upload(instance, field_name)


def _generate_after_save(sender, instance, **kwargs):
    social_fields = SOCIAL_FIELDS.get(sender._meta.label, ())
    for field_name in IMAGE_FIELDS[sender._meta.label]:
        field_file = getattr(instance, field_name)
        if field_file:
            transaction.on_commit(
                lambda name=field_file.name, social=field_name in social_fields: generate_variants_safely(
                    name, social=social,
                ),
            )


def connect_signals():
    from django.apps import apps

    for label in IMAGE_FIELDS:
        model = apps.get_model(label)
        pre_save.connect(_cap_uploads, sender=model, dispatch_uid=f"cap-uploads-{label}")
        post_save.connect(_generate_after_save, sender=model, dispatch_uid=f"image-variants-{label}")


# ---------------------------------------------------------------------------
# Static theme images
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def static_manifest():
    """{'images/...jpg': {'width', 'height', 'widths'}} written by
    optimise_static_images. Empty if it hasn't been run."""
    from django.contrib.staticfiles import finders
    from django.contrib.staticfiles.storage import staticfiles_storage

    try:
        path = finders.find(STATIC_MANIFEST)
        if path:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        with staticfiles_storage.open(STATIC_MANIFEST) as fh:
            return json.load(fh)
    except Exception:
        logger.warning("Static image manifest %s not found", STATIC_MANIFEST)
        return {}


# ---------------------------------------------------------------------------
# Social-share image (roadmap 4B): one 1200x630 JPEG per main image
# ---------------------------------------------------------------------------
# WhatsApp and Facebook handle JPEG more reliably than WebP for link
# previews, so main images also get a JPEG cropped to the 1.91:1 share size.
SOCIAL_SIZE = (1200, 630)
SOCIAL_MAX_BYTES = 300 * 1024
SOCIAL_FIELDS = {
    "developments.Project": ("main_image",),
    "developments.Property": ("main_image",),
}


def social_name(name):
    """'projects/pool.jpg' -> 'resized/projects/pool_jpg-og.jpg'."""
    path = PurePosixPath(name)
    return str(PurePosixPath(MEDIA_VARIANT_ROOT) / path.parent / f"{path.name.replace('.', '_')}-og.jpg")


def encode_social_jpeg(image):
    """1200x630 JPEG bytes of `image` (upright), centre-cropped to fit,
    at the best quality that stays under SOCIAL_MAX_BYTES."""
    fitted = ImageOps.fit(image.convert("RGB"), SOCIAL_SIZE, Image.Resampling.LANCZOS)
    for quality in (85, 80, 75, 70, 65, 60):
        buffer = io.BytesIO()
        fitted.save(buffer, "JPEG", quality=quality, optimize=True, progressive=True)
        if buffer.tell() <= SOCIAL_MAX_BYTES:
            break
    return buffer.getvalue()


def generate_social_image(name, *, storage=None, force=False):
    """Create the share JPEG for stored image `name` if missing. True if written."""
    storage = storage or default_storage
    target = social_name(name)
    if storage.exists(target) and not force:
        return False
    with storage.open(name, "rb") as fh:
        image = ImageOps.exif_transpose(Image.open(fh))
        image.load()
    data = encode_social_jpeg(image)
    if storage.exists(target):
        storage.delete(target)
    storage.save(target, ContentFile(data))
    cache.delete(_social_cache_key(name))
    return True


def social_image_exists(name):
    """Cached: does the share JPEG for `name` exist?"""
    key = _social_cache_key(name)
    exists = cache.get(key)
    if exists is None:
        exists = default_storage.exists(social_name(name))
        cache.set(key, exists, CACHE_COMPLETE if exists else CACHE_INCOMPLETE)
    return exists


def _social_cache_key(name):
    return "img-social:v1:" + hashlib.md5(name.encode()).hexdigest()  # noqa: S324 (cache key)

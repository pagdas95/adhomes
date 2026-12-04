"""Create WebP copies of the theme's static images used by the templates
(roadmap 4.1) and write static/images/optimised/manifest.json.

A development tool: run it locally after adding or replacing one of the
images below, then commit the output. The originals stay where they are.

    python manage.py optimise_static_images
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from PIL import Image
from PIL import ImageOps

from adhomes.developments import images

# Static images referenced through {% img %} in the templates.
STATIC_IMAGES = [
    "images/hero/hero-9/aradipou.jpg",
    "images/hero/hero-9/kiti.jpg",
    "images/hero/hero-9/livadia.jpg",
    "images/imageSlider/2/doubleroom.png",
    "images/imageSlider/2/luxury.png",
    "images/imageSlider/3/bathroom.jpg",
    "images/imageSlider/3/kitchen.jpg",
    "images/imageSlider/3/luxury.png",
    "images/imageSlider/3/pool.jpg",
    "images/tabs/1/airport.jpg",
    "images/tabs/1/beach.jpeg",
    "images/tabs/1/hostipal.jpg",
    "images/tabs/1/mall1.webp",
    "images/tabs/2/map4.png",
]


class Command(BaseCommand):
    help = "Create WebP copies of the static theme images and their manifest."

    def handle(self, *args, **options):
        root = Path(settings.STATICFILES_DIRS[0])
        manifest = {}
        before = after = 0
        for path in STATIC_IMAGES:
            source = root / path
            with Image.open(source) as image:
                width, height = images.upright_size(image)
                upright = ImageOps.exif_transpose(image)
                upright.load()
            widths = images.target_widths(width)
            for w in widths:
                target = root / images.variant_name(path, w, images.STATIC_VARIANT_ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(images.encode_webp(upright, w))
                after += target.stat().st_size if w == widths[-1] else 0
            before += source.stat().st_size
            manifest[path] = {"width": width, "height": height, "widths": widths}
            self.stdout.write(f"{path}: {width}x{height} -> {', '.join(f'{w}w' for w in widths)}")
        out = root / images.STATIC_MANIFEST
        out.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(
            f"{len(manifest)} images. Originals {before // 1024} KB; largest WebP copies {after // 1024} KB.",
        ))

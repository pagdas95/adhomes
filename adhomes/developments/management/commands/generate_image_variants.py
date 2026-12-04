"""Create the resized WebP copies of every uploaded image (roadmap 4.1), plus
the 1200x630 JPEG share image of each project/property main image (4B).

Safe to run more than once: existing copies are skipped (use --force to
rewrite them). Originals are only read, never changed.

    python manage.py generate_image_variants
"""

from django.apps import apps
from django.core.management.base import BaseCommand

from adhomes.developments import images


class Command(BaseCommand):
    help = (
        "Create resized WebP copies (400/800/1200/1600 px) of all uploaded images, "
        "and a 1200x630 JPEG share image for project/property main images."
    )

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Rewrite copies that already exist.")

    def handle(self, *args, **options):
        seen, created, social, failed = set(), 0, 0, []
        for label, fields in images.IMAGE_FIELDS.items():
            model = apps.get_model(label)
            social_fields = images.SOCIAL_FIELDS.get(label, ())
            for obj in model.objects.all().iterator():
                for field_name in fields:
                    field_file = getattr(obj, field_name)
                    if not field_file or field_file.name in seen:
                        continue
                    seen.add(field_file.name)
                    try:
                        created += images.generate_variants(field_file.name, force=options["force"])
                        if field_name in social_fields:
                            social += images.generate_social_image(field_file.name, force=options["force"])
                    except Exception as exc:  # noqa: BLE001 (report and carry on)
                        failed.append(f"{label} #{obj.pk} {field_name}: {field_file.name} ({exc})")
        self.stdout.write(
            f"Images checked: {len(seen)}. Copies created: {created}. Share images (1200x630 JPEG) created: {social}.",
        )
        for line in failed:
            self.stderr.write(self.style.WARNING(f"Skipped {line}"))
        if not failed:
            self.stdout.write(self.style.SUCCESS("Done."))

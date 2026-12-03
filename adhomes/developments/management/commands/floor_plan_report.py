"""List every property's floor plan so wrong images can be spotted.

Read-only by default. Optionally clears the floor_plan field of named
properties (the image file itself is never deleted):

    python manage.py floor_plan_report
    python manage.py floor_plan_report --clear kalavryton-10-aradippou-houses        # dry run
    python manage.py floor_plan_report --clear kalavryton-10-aradippou-houses --yes  # apply
"""

from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from adhomes.developments.models import Property

# Filenames that look like a theme map or a camera/exterior photo rather than a plan.
SUSPECT_HINTS = ("map", "photo", "img_", "dsc", "whatsapp", "exterior", "pool")


class Command(BaseCommand):
    help = "Report property floor plans; optionally clear the field for given slugs."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear", nargs="+", metavar="SLUG", default=[],
            help="Property slugs whose floor_plan field should be emptied.",
        )
        parser.add_argument(
            "--yes", action="store_true",
            help="Actually clear the field. Without it, --clear is a dry run.",
        )

    def handle(self, *args, clear, yes, **options):
        rows = Property.objects.select_related("project").order_by("project__name", "name")
        self.stdout.write(f"{'slug':48} {'status':18} floor_plan")
        for prop in rows:
            name = prop.floor_plan.name
            flag = ""
            if name and any(hint in name.lower() for hint in SUSPECT_HINTS):
                flag = "  <-- check: filename looks like a map/photo"
            elif name and name == prop.main_image.name:
                flag = "  <-- check: same file as main image"
            self.stdout.write(f"{prop.slug:48} {prop.status:18} {name or '-'}{flag}")

        if not clear:
            return

        found = {p.slug: p for p in Property.objects.filter(slug__in=clear)}
        missing = sorted(set(clear) - set(found))
        if missing:
            raise CommandError(f"Unknown slug(s): {', '.join(missing)}")

        self.stdout.write("")
        for slug in clear:
            prop = found[slug]
            if not prop.floor_plan:
                self.stdout.write(f"{slug}: no floor plan set, nothing to do")
                continue
            if yes:
                old = prop.floor_plan.name
                prop.floor_plan = ""
                prop.save(update_fields=["floor_plan", "updated"])
                self.stdout.write(self.style.SUCCESS(f"{slug}: cleared (file kept: {old})"))
            else:
                self.stdout.write(f"{slug}: would clear {prop.floor_plan.name} (dry run, add --yes)")

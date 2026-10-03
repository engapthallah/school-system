import os
from django.core.management.base import BaseCommand
from django.conf import settings
from apps.students.models import StudentDocument, Student
from apps.core.storage import PrivateFileSystemStorage, UnsafeStoragePath, resolve_inside_root


class Command(BaseCommand):
    help = "Reports and optionally cleans up orphan private files and missing DB document records."

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Apply deletion of orphan files from storage. Default is dry-run mode.',
        )

    def handle(self, *args, **options):
        apply_changes = options['apply']
        storage = PrivateFileSystemStorage()
        storage_root = storage.location

        self.stdout.write(f"Scanning private storage directory: {storage_root}")

        # Collect DB references
        db_doc_paths = set(StudentDocument.objects.values_list('file_path', flat=True))
        db_photo_paths = set(Student.objects.exclude(photo='').values_list('photo', flat=True))
        all_db_paths = set(filter(None, db_doc_paths.union(db_photo_paths)))

        # Collect files on disk
        files_on_disk = set()
        if os.path.exists(storage_root):
            for root, _, files in os.walk(storage_root):
                for f in files:
                    rel_path = os.path.relpath(os.path.join(root, f), storage_root)
                    rel_path = rel_path.replace('\\', '/')
                    files_on_disk.add(rel_path)

        normalized_db_paths = {p.replace('\\', '/') for p in all_db_paths}

        orphan_files = files_on_disk - normalized_db_paths
        missing_db_records = normalized_db_paths - files_on_disk

        self.stdout.write(self.style.NOTICE(f"\n--- CLEANUP ORPHAN FILES REPORT ({'APPLY MODE' if apply_changes else 'DRY RUN'}) ---"))
        self.stdout.write(f"Files on disk: {len(files_on_disk)}")
        self.stdout.write(f"Database references: {len(normalized_db_paths)}")
        self.stdout.write(f"Orphan files on disk (no DB row): {len(orphan_files)}")
        self.stdout.write(f"Missing files on disk (DB row exists): {len(missing_db_records)}")

        if orphan_files:
            self.stdout.write("\nOrphan files:")
            for f in sorted(orphan_files):
                self.stdout.write(f" - {f}")
                if apply_changes:
                    try:
                        full_p = resolve_inside_root(storage_root, f)
                    except UnsafeStoragePath as e:
                        self.stdout.write(self.style.WARNING(f"   Skipped unsafe path (not deleted): {f} ({e})"))
                        continue
                    if full_p.is_file():
                        full_p.unlink()
                        self.stdout.write(self.style.SUCCESS(f"   Deleted orphan file: {f}"))

        if missing_db_records:
            self.stdout.write("\nMissing DB records (file missing from disk):")
            for r in sorted(missing_db_records):
                self.stdout.write(f" - {r}")

        if not apply_changes and (orphan_files or missing_db_records):
            self.stdout.write(self.style.WARNING("\nDry-run complete. No files were deleted. Re-run with --apply to delete orphan files."))
        else:
            self.stdout.write(self.style.SUCCESS("\nCleanup complete."))

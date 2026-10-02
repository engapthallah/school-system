from django.core.files.storage import FileSystemStorage
from django.conf import settings


class PrivateFileSystemStorage(FileSystemStorage):
    """Dedicated private file storage backend preventing public URL exposure."""
    
    def __init__(self, location=None, base_url=None):
        if location is None:
            location = getattr(settings, 'PRIVATE_MEDIA_ROOT', str(settings.BASE_DIR / 'private_media'))
        super().__init__(location=location, base_url=None)

    def url(self, name):
        raise NotImplementedError("Private storage files do not expose public URLs.")

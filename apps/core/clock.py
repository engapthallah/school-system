from django.utils import timezone


def get_today():
    """Return today's date in the project timezone (Africa/Mogadishu).

    Tests can monkeypatch this function to freeze or simulate time.
    """
    return timezone.localdate()

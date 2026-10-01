import pytest
from django.core.management import call_command, CommandError
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings


def test_seed_data_refuses_when_debug_false():
    """Test seed_data management command raises CommandError if DEBUG is False."""
    with override_settings(DEBUG=False):
        with pytest.raises(CommandError) as exc_info:
            call_command('seed_data')
        assert "strictly prohibited" in str(exc_info.value)


def test_production_settings_fails_without_secret_key(monkeypatch):
    """Test loading production settings raises ImproperlyConfigured if SECRET_KEY is missing or default."""
    monkeypatch.setenv('SECRET_KEY', '')
    monkeypatch.setenv('ALLOWED_HOSTS', 'school.com')
    
    with pytest.raises(ImproperlyConfigured) as exc_info:
        import config.settings.prod  # noqa
    assert "SECRET_KEY" in str(exc_info.value)

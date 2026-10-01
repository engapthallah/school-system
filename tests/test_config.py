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


def test_docker_exposure_no_db_redis_on_all_interfaces():
    """Test docker-compose.yml fails if DB (5432) or Redis (6379) ports are published on 0.0.0.0 or without loopback binding."""
    from pathlib import Path
    compose_path = Path(__file__).resolve().parent.parent / 'docker-compose.yml'
    content = compose_path.read_text()
    
    import re
    # Match any port line like - "5432:5432" or - "0.0.0.0:5432:5432"
    port_lines = re.findall(r'-\s*["\']?([^"\':\n]+:)?(5432|6379):', content)
    for host_prefix, port in port_lines:
        assert host_prefix.strip(':') == '127.0.0.1', (
            f"Port {port} in docker-compose.yml must be bound to 127.0.0.1 only (found '{host_prefix}{port}')."
        )


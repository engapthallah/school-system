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


def validate_compose_port_exposure(compose_data):
    """Validates that:
    1. Redis and Celery services publish no ports.
    2. Every published port across all services is explicitly bound to loopback (127.0.0.1).
    3. Bare ports (e.g. '8000:8000') or all-interface bindings (e.g. '0.0.0.0:5432:5432') are rejected.
    """
    services = compose_data.get('services', {})
    for service_name, service_cfg in services.items():
        ports = service_cfg.get('ports', [])
        if service_name in ('redis', 'celery', 'celery_worker') and ports:
            raise AssertionError(
                f"Service '{service_name}' must not publish any ports to the host (found: {ports})."
            )
        for port_entry in ports:
            if isinstance(port_entry, str):
                if not port_entry.startswith('127.0.0.1:'):
                    raise AssertionError(
                        f"Service '{service_name}' has port '{port_entry}' not bound to 127.0.0.1."
                    )
            elif isinstance(port_entry, dict):
                host_ip = port_entry.get('host_ip', '')
                if host_ip != '127.0.0.1':
                    raise AssertionError(
                        f"Service '{service_name}' has port mapping with host_ip='{host_ip}', expected '127.0.0.1'."
                    )


def test_docker_exposure_no_db_redis_on_all_interfaces():
    """Test docker-compose.yml: every published port must be loopback (127.0.0.1) only, and redis/celery publish no ports."""
    import yaml
    from pathlib import Path
    compose_path = Path(__file__).resolve().parent.parent / 'docker-compose.yml'
    with open(compose_path, 'r', encoding='utf-8') as f:
        compose_data = yaml.safe_load(f)
    
    validate_compose_port_exposure(compose_data)


def test_docker_exposure_validator_meta_tests():
    """Meta-test: proves validate_compose_port_exposure rejects 0.0.0.0, bare ports, and redis/celery port publishing."""
    # Rejects 0.0.0.0 binding
    with pytest.raises(AssertionError, match="not bound to 127.0.0.1"):
        validate_compose_port_exposure({
            'services': {
                'db': {'ports': ['0.0.0.0:5432:5432']}
            }
        })

    # Rejects bare port mapping without host IP
    with pytest.raises(AssertionError, match="not bound to 127.0.0.1"):
        validate_compose_port_exposure({
            'services': {
                'web': {'ports': ['8000:8000']}
            }
        })

    # Rejects redis publishing a port
    with pytest.raises(AssertionError, match="must not publish any ports"):
        validate_compose_port_exposure({
            'services': {
                'redis': {'ports': ['127.0.0.1:6379:6379']}
            }
        })

    # Rejects celery publishing a port
    with pytest.raises(AssertionError, match="must not publish any ports"):
        validate_compose_port_exposure({
            'services': {
                'celery_worker': {'ports': ['127.0.0.1:5555:5555']}
            }
        })


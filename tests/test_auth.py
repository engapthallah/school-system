import pytest
from django.urls import reverse
from apps.accounts.models import AuthEvent, User


def test_login_with_phone_number_success(client, teacher_user):
    """Test successful login using phone number."""
    response = client.post(reverse('accounts:login'), {
        'username': teacher_user.phone_number,
        'password': 'Password123!'
    })
    assert response.status_code == 302
    assert response.url == reverse('core:dashboard')
    
    # Assert AuthEvent recorded LOGIN_SUCCESS
    event = AuthEvent.objects.filter(user=teacher_user, event_type=AuthEvent.EVENT_LOGIN_SUCCESS).first()
    assert event is not None
    assert event.username_or_phone_attempted == teacher_user.phone_number


def test_login_with_email_success(client, teacher_user):
    """Test successful login using email address."""
    response = client.post(reverse('accounts:login'), {
        'username': teacher_user.email,
        'password': 'Password123!'
    })
    assert response.status_code == 302
    assert response.url == reverse('core:dashboard')
    
    event = AuthEvent.objects.filter(user=teacher_user, event_type=AuthEvent.EVENT_LOGIN_SUCCESS).first()
    assert event is not None


def test_login_failure_records_auth_event(client, teacher_user):
    """Test failed login records AuthEvent with LOGIN_FAILURE."""
    response = client.post(reverse('accounts:login'), {
        'username': teacher_user.phone_number,
        'password': 'WrongPassword123!'
    })
    assert response.status_code == 200
    
    event = AuthEvent.objects.filter(username_or_phone_attempted=teacher_user.phone_number, event_type=AuthEvent.EVENT_LOGIN_FAILURE).first()
    assert event is not None


def test_must_change_password_redirect(client, must_change_password_user):
    """Test that users flagged with must_change_password=True are redirected to password change view."""
    client.force_login(must_change_password_user)
    
    # Attempt to access dashboard
    response = client.get(reverse('core:dashboard'))
    assert response.status_code == 302
    assert response.url == reverse('accounts:force_password_change')


def test_force_password_change_clears_flag(client, must_change_password_user):
    """Test updating password clears must_change_password flag and grants access."""
    client.force_login(must_change_password_user)
    
    response = client.post(reverse('accounts:force_password_change'), {
        'password': 'BrandNewPassword123!',
        'password_confirm': 'BrandNewPassword123!'
    })
    assert response.status_code == 302
    assert response.url == reverse('core:dashboard')
    
    must_change_password_user.refresh_from_db()
    assert must_change_password_user.must_change_password is False


def test_public_signup_disabled_and_returns_404(client):
    """Test that self-registration URLs do not exist and return 404 Not Found."""
    response_register = client.get('/accounts/register/')
    assert response_register.status_code == 404

    response_signup = client.get('/accounts/signup/')
    assert response_signup.status_code == 404

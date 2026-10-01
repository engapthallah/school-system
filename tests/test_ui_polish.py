import pytest
from django.urls import reverse
from django.contrib.auth import get_user_model
from apps.accounts.models import Role, UserProfile
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from datetime import date

User = get_user_model()


def create_user_with_role(roles_dict, role_code, phone, email, name):
    user = User.objects.create_user(
        phone_number=phone,
        email=email,
        password='Password123!',
        first_name=name,
        last_name='User',
        must_change_password=False
    )
    user.roles.add(roles_dict[role_code])
    UserProfile.objects.create(user=user)
    return user


@pytest.fixture
def all_role_users(create_roles):
    users = {
        RoleCode.ADMIN: create_user_with_role(create_roles, RoleCode.ADMIN, '+252615000001', 'admin@school.com', 'Admin'),
        RoleCode.HEAD_TEACHER: create_user_with_role(create_roles, RoleCode.HEAD_TEACHER, '+252615000002', 'head@school.com', 'HeadTeacher'),
        RoleCode.REGISTRAR: create_user_with_role(create_roles, RoleCode.REGISTRAR, '+252615000003', 'registrar@school.com', 'Registrar'),
        RoleCode.ACCOUNTANT: create_user_with_role(create_roles, RoleCode.ACCOUNTANT, '+252615000004', 'accountant@school.com', 'Accountant'),
        RoleCode.TEACHER: create_user_with_role(create_roles, RoleCode.TEACHER, '+252615000005', 'teacher@school.com', 'Teacher'),
        RoleCode.PARENT: create_user_with_role(create_roles, RoleCode.PARENT, '+252615000006', 'parent@school.com', 'Parent'),
    }
    return users


def test_sidebar_navigation_items_per_role(client, all_role_users):
    """Test sidebar items rendered per role: Admin, Head Teacher, Registrar, Accountant, Teacher, Parent."""
    
    # 1. Admin Role
    client.force_login(all_role_users[RoleCode.ADMIN])
    res = client.get(reverse('core:dashboard'))
    assert res.status_code == 200
    nav_titles = [item['title'] for item in res.context['sidebar_nav_items']]
    assert 'Dashboard' in nav_titles
    assert 'Students Directory' in nav_titles
    assert 'Admission Wizard' in nav_titles
    assert 'Academic Setup' in nav_titles
    assert 'Fees & Billing' not in nav_titles

    # 2. Head Teacher Role
    client.force_login(all_role_users[RoleCode.HEAD_TEACHER])
    res = client.get(reverse('core:dashboard'))
    assert res.status_code == 200
    nav_titles = [item['title'] for item in res.context['sidebar_nav_items']]
    assert 'Dashboard' in nav_titles
    assert 'Students Directory' in nav_titles
    assert 'Admission Wizard' in nav_titles
    assert 'Academic Setup' in nav_titles
    assert 'Fees & Billing' not in nav_titles

    # 3. Registrar Role
    client.force_login(all_role_users[RoleCode.REGISTRAR])
    res = client.get(reverse('core:dashboard'))
    assert res.status_code == 200
    nav_titles = [item['title'] for item in res.context['sidebar_nav_items']]
    assert 'Dashboard' in nav_titles
    assert 'Students Directory' in nav_titles
    assert 'Admission Wizard' in nav_titles
    assert 'Academic Setup' in nav_titles
    assert 'Fees & Billing' not in nav_titles

    # 4. Accountant Role
    client.force_login(all_role_users[RoleCode.ACCOUNTANT])
    res = client.get(reverse('core:dashboard'))
    assert res.status_code == 200
    nav_titles = [item['title'] for item in res.context['sidebar_nav_items']]
    assert 'Dashboard' in nav_titles
    assert 'Students Directory' in nav_titles
    assert 'Academic Setup' not in nav_titles
    assert 'Fees & Billing' not in nav_titles

    # 5. Teacher Role
    client.force_login(all_role_users[RoleCode.TEACHER])
    res = client.get(reverse('core:dashboard'))
    assert res.status_code == 200
    nav_titles = [item['title'] for item in res.context['sidebar_nav_items']]
    assert 'Dashboard' in nav_titles
    assert 'Students Directory' not in nav_titles
    assert 'Academic Setup' not in nav_titles

    # 6. Parent Role
    client.force_login(all_role_users[RoleCode.PARENT])
    res = client.get(reverse('core:dashboard'))
    assert res.status_code == 200
    nav_titles = [item['title'] for item in res.context['sidebar_nav_items']]
    assert 'Dashboard' in nav_titles
    assert 'My Children' in nav_titles
    assert 'Students Directory' not in nav_titles
    assert 'Academic Setup' not in nav_titles


def test_breadcrumbs_on_key_pages(client, all_role_users):
    """Test breadcrumb navigation rendering across key pages."""
    client.force_login(all_role_users[RoleCode.ADMIN])

    # Academic Setup Hub
    res = client.get(reverse('academics:hub'))
    assert res.status_code == 200
    assert 'Home' in res.content.decode()
    assert 'Academic Setup' in res.content.decode()

    # Students Directory
    res = client.get(reverse('students:directory'))
    assert res.status_code == 200
    assert 'Home' in res.content.decode()
    assert 'Students Directory' in res.content.decode()

    # Admission Wizard
    res = client.get(reverse('students:admission_wizard'))
    assert res.status_code == 200
    assert 'Home' in res.content.decode()
    assert 'Admission Wizard' in res.content.decode()


def test_hub_empty_state_actions_and_onboarding(client, all_role_users):
    """Test guided onboarding checklist and CTA buttons when no active year exists."""
    client.force_login(all_role_users[RoleCode.ADMIN])
    
    # Ensure no current year
    AcademicYear.objects.all().update(is_current=False)

    res = client.get(reverse('academics:hub'))
    assert res.status_code == 200
    content = res.content.decode()

    # Verify Onboarding checklist rendered
    assert 'Academic Setup Checklist' in content
    assert '1. Academic Year' in content
    assert '2. Add Terms' in content
    assert '3. Class Sections' in content
    assert '4. Subjects' in content

    # Verify CTA buttons
    assert '+ Create Academic Year' in content
    assert '+ Add Academic Year' in content
    assert '+ Add Term' in content
    assert '+ Add Grade Level' in content
    assert '+ Add Section' in content
    assert '+ Add Subject' in content


def test_grade_levels_table_columns_and_actions(client, all_role_users):
    """Test grade levels table renders active status, age range, edit, and archive modals."""
    client.force_login(all_role_users[RoleCode.ADMIN])

    grade = GradeLevel.objects.create(
        short_code='G10',
        name='Grade 10 Test',
        order=15,
        min_age_years=14,
        max_age_years=16,
        is_active=True
    )

    res = client.get(reverse('academics:hub'))
    assert res.status_code == 200
    content = res.content.decode()

    assert 'G10' in content
    assert 'Grade 10 Test' in content
    assert '14–16 yrs' in content
    assert 'Edit' in content
    assert 'Archive' in content


def test_school_name_identity_context_processor(client, settings):
    """Test SCHOOL_NAME setting is exposed to templates via context processor."""
    settings.SCHOOL_NAME = 'St. Jude Academy'
    
    res = client.get(reverse('accounts:login'))
    assert res.status_code == 200
    content = res.content.decode()
    assert 'St. Jude Academy' in content

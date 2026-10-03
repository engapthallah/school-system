"""Task 3: resolved-path containment and explicit image pixel limit (new tests only)."""
import io
import os
import uuid
import warnings

import pytest
from PIL import Image, ImageFile
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from apps.core.storage import UnsafeStoragePath, is_within_root, resolve_inside_root
from apps.students.models import Student, StudentDocument
from apps.students.services import validate_and_process_upload


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _jpeg_bytes(width, height):
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color='blue').save(buf, format='JPEG')
    return buf.getvalue()


def _make_symlink(link, target, target_is_directory=False):
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(
            "Symlink creation is not permitted for this user/OS "
            f"(on Windows it needs Developer Mode or an elevated shell): {exc}"
        )


@pytest.fixture
def media_layout(tmp_path):
    """private_media root plus a sibling 'private_media_evil' that shares the string prefix."""
    root = tmp_path / 'private_media'
    root.mkdir()
    evil_dir = tmp_path / 'private_media_evil'
    evil_dir.mkdir()
    secret = evil_dir / 'secret.pdf'
    secret.write_bytes(b'%PDF-1.4 TOP SECRET OUTSIDE ROOT')
    return {'root': root, 'evil_dir': evil_dir, 'secret': secret}


# --------------------------------------------------------------------------
# PATH SAFETY: helper unit tests
# --------------------------------------------------------------------------
def test_path_normal_uuid_path_inside_root_is_accepted(media_layout):
    root = media_layout['root']
    name = f"{uuid.uuid4().hex}.pdf"
    (root / name).write_bytes(b'%PDF-1.4')
    assert resolve_inside_root(root, name) == (root / name).resolve()

    (root / 'photos').mkdir()
    nested = f"photos/{uuid.uuid4().hex}.jpg"
    (root / nested).write_bytes(b'x')
    assert resolve_inside_root(root, nested) == (root / nested).resolve()


def test_path_sibling_directory_sharing_prefix_is_rejected(media_layout):
    root, secret = media_layout['root'], media_layout['secret']
    # Proves this case really exercises the old flaw: a string-prefix check would accept it.
    assert str(secret.resolve()).startswith(str(root.resolve()))
    assert is_within_root(root, secret) is False
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(root, '../private_media_evil/secret.pdf')
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(root, str(secret))


@pytest.mark.parametrize('candidate', [
    '../secret.txt',
    'photos/../../secret.txt',
    'photos/../x.pdf',
    '..\\secret.txt',
    'photos\\..\\..\\secret.txt',
    '..',
])
def test_path_with_parent_segments_is_rejected(media_layout, candidate):
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(media_layout['root'], candidate)


@pytest.mark.parametrize('candidate', [
    '/etc/passwd',
    '\\Windows\\win.ini',
    'C:\\Windows\\win.ini',
    'C:/Windows/win.ini',
    'C:secret.txt',
    '\\\\server\\share\\x.pdf',
])
def test_path_absolute_is_rejected(media_layout, candidate):
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(media_layout['root'], candidate)


def test_path_absolute_path_pointing_inside_root_is_still_rejected(media_layout):
    root = media_layout['root']
    inside = root / f"{uuid.uuid4().hex}.pdf"
    inside.write_bytes(b'%PDF-1.4')
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(root, str(inside))


@pytest.mark.parametrize('candidate', ['', '.', None, 'abc\x00.pdf'])
def test_path_empty_dot_none_and_nul_are_rejected(media_layout, candidate):
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(media_layout['root'], candidate)


def test_path_symlinked_file_is_rejected(media_layout):
    root, secret = media_layout['root'], media_layout['secret']
    _make_symlink(root / 'link.pdf', secret)
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(root, 'link.pdf')


def test_path_symlinked_directory_is_rejected(media_layout):
    root, evil_dir = media_layout['root'], media_layout['evil_dir']
    _make_symlink(root / 'linkdir', evil_dir, target_is_directory=True)
    with pytest.raises(UnsafeStoragePath):
        resolve_inside_root(root, 'linkdir/secret.pdf')


# --------------------------------------------------------------------------
# PATH SAFETY: every read / serve / delete call site
# --------------------------------------------------------------------------
def test_download_view_rejects_sibling_prefix_and_absolute_paths(client, admin_user, settings, media_layout):
    settings.PRIVATE_MEDIA_ROOT = str(media_layout['root'])
    admin_user.must_change_password = False
    admin_user.save(update_fields=['must_change_password'])
    client.force_login(admin_user)
    student = Student.objects.create(first_name="Sib", last_name="Ling", date_of_birth="2016-01-01", gender="MALE")

    for bad_path in ['../private_media_evil/secret.pdf', str(media_layout['secret'])]:
        doc = StudentDocument.objects.create(
            student=student, document_type='OTHER', file_path=bad_path,
            original_filename='secret.pdf', file_size=10, uploaded_by=admin_user,
        )
        res = client.get(reverse('students:download_document', kwargs={'pk': student.id, 'doc_id': doc.id}))
        assert res.status_code == 403, bad_path
        assert b'TOP SECRET' not in res.content

    # Positive control: a normal UUID file inside the root is served.
    good_name = f"{uuid.uuid4().hex}.pdf"
    (media_layout['root'] / good_name).write_bytes(b'%PDF-1.4 inside root')
    good_doc = StudentDocument.objects.create(
        student=student, document_type='OTHER', file_path=good_name,
        original_filename='ok.pdf', file_size=20, uploaded_by=admin_user,
        detected_content_type='application/pdf',
    )
    res_ok = client.get(reverse('students:download_document', kwargs={'pk': student.id, 'doc_id': good_doc.id}))
    assert res_ok.status_code == 200
    assert b''.join(res_ok.streaming_content) == b'%PDF-1.4 inside root'


def test_photo_view_rejects_path_outside_root(client, admin_user, settings, media_layout):
    settings.PRIVATE_MEDIA_ROOT = str(media_layout['root'])
    admin_user.must_change_password = False
    admin_user.save(update_fields=['must_change_password'])
    client.force_login(admin_user)
    student = Student.objects.create(first_name="Pho", last_name="To", date_of_birth="2016-01-01", gender="FEMALE")
    Student.objects.filter(id=student.id).update(photo='../private_media_evil/secret.pdf')

    res = client.get(reverse('students:serve_photo', kwargs={'pk': student.id}))
    assert res.status_code == 403
    assert b'TOP SECRET' not in res.content


def test_cleanup_orphan_files_never_deletes_through_symlink(settings, media_layout):
    root, secret = media_layout['root'], media_layout['secret']
    settings.PRIVATE_MEDIA_ROOT = str(root)
    _make_symlink(root / 'evil_link.pdf', secret)
    (root / 'real_orphan.pdf').write_bytes(b'%PDF-1.4 orphan')

    out = io.StringIO()
    call_command('cleanup_orphan_files', '--apply', stdout=out)
    output = out.getvalue()

    assert secret.exists(), "file outside the root must never be deleted"
    assert "Skipped unsafe path (not deleted): evil_link.pdf" in output
    assert not (root / 'real_orphan.pdf').exists(), "a normal orphan inside the root is still deleted"


# --------------------------------------------------------------------------
# IMAGE LIMITS
# --------------------------------------------------------------------------
@pytest.mark.parametrize('category', ['PHOTO', 'DOCUMENT'])
def test_image_at_1_5x_limit_is_rejected_before_decode(settings, tmp_path, monkeypatch, category):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    settings.MAX_IMAGE_PIXELS = 10_000
    verify_calls = []
    monkeypatch.setattr(ImageFile.ImageFile, 'verify', lambda self: verify_calls.append(self))

    upload = SimpleUploadedFile("big.jpg", _jpeg_bytes(150, 100), content_type="image/jpeg")  # 15,000 px = 1.5x
    with pytest.raises(ValidationError, match="exceeds max pixels"):
        validate_and_process_upload(upload, category=category)
    assert verify_calls == [], "verify()/decode must not run for an over-limit image"
    assert list(tmp_path.iterdir()) == [], "nothing may be written for a rejected image"


@pytest.mark.parametrize('category', ['PHOTO', 'DOCUMENT'])
def test_image_just_under_limit_is_accepted(settings, tmp_path, category):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    settings.MAX_IMAGE_PIXELS = 10_000
    upload = SimpleUploadedFile("ok.jpg", _jpeg_bytes(99, 101), content_type="image/jpeg")  # 9,999 px
    res = validate_and_process_upload(upload, category=category)
    assert (tmp_path / res['file_path']).is_file()


def test_image_upload_leaves_global_pillow_max_image_pixels_unchanged(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    before = Image.MAX_IMAGE_PIXELS
    settings.MAX_IMAGE_PIXELS = 10_000

    validate_and_process_upload(SimpleUploadedFile("a.jpg", _jpeg_bytes(50, 50), content_type="image/jpeg"), category='PHOTO')
    assert Image.MAX_IMAGE_PIXELS == before

    with pytest.raises(ValidationError):
        validate_and_process_upload(SimpleUploadedFile("b.jpg", _jpeg_bytes(150, 100), content_type="image/jpeg"), category='PHOTO')
    assert Image.MAX_IMAGE_PIXELS == before


def test_pillow_decompression_bomb_warning_is_treated_as_error(settings, tmp_path):
    """An image in Pillow's warn-only band (1x-2x of Pillow's own global) must be rejected.

    The global Image.MAX_IMAGE_PIXELS is only read here, never assigned. The project setting
    is raised above it so that Pillow's warning, not the explicit check, is what fires.
    """
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    pillow_limit = Image.MAX_IMAGE_PIXELS
    settings.MAX_IMAGE_PIXELS = pillow_limit * 3
    width = 10_000
    height = pillow_limit // width + 100  # just above Pillow's global, far below 2x
    buf = io.BytesIO()
    Image.new('1', (width, height)).save(buf, format='PNG')
    png = buf.getvalue()

    # Precondition: without escalation Pillow only warns (does not raise) for this image.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        with Image.open(io.BytesIO(png)) as im:
            assert im.size == (width, height)
    assert any(issubclass(w.category, Image.DecompressionBombWarning) for w in caught)

    with pytest.raises(ValidationError, match="exceeds max pixels"):
        validate_and_process_upload(SimpleUploadedFile("bomb.png", png, content_type="image/png"), category='DOCUMENT')
    assert Image.MAX_IMAGE_PIXELS == pillow_limit

from django.db import migrations


FORWARD_SQL = """
CREATE OR REPLACE FUNCTION prevent_staff_attendance_correction_update_or_delete()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Table % is append-only. UPDATE and DELETE operations are prohibited.', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS staff_attendance_correction_prevent_update_delete ON attendance_staffattendancecorrection;
CREATE TRIGGER staff_attendance_correction_prevent_update_delete
BEFORE UPDATE OR DELETE ON attendance_staffattendancecorrection
FOR EACH ROW EXECUTE FUNCTION prevent_staff_attendance_correction_update_or_delete();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS staff_attendance_correction_prevent_update_delete ON attendance_staffattendancecorrection;
DROP FUNCTION IF EXISTS prevent_staff_attendance_correction_update_or_delete();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0003_staffattendancerecord_staffattendancecorrection_and_more'),
    ]

    operations = [
        migrations.RunSQL(FORWARD_SQL, REVERSE_SQL),
    ]

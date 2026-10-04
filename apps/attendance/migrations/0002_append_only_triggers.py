from django.db import migrations


FORWARD_SQL = """
CREATE OR REPLACE FUNCTION prevent_attendance_correction_update_or_delete()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Table % is append-only. UPDATE and DELETE operations are prohibited.', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS attendance_correction_prevent_update_delete ON attendance_attendancecorrection;
CREATE TRIGGER attendance_correction_prevent_update_delete
BEFORE UPDATE OR DELETE ON attendance_attendancecorrection
FOR EACH ROW EXECUTE FUNCTION prevent_attendance_correction_update_or_delete();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS attendance_correction_prevent_update_delete ON attendance_attendancecorrection;
DROP FUNCTION IF EXISTS prevent_attendance_correction_update_or_delete();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0001_initial'),
        ('core', '0002_append_only_triggers'),
    ]

    operations = [
        migrations.RunSQL(FORWARD_SQL, REVERSE_SQL),
    ]

from django.db import migrations


FORWARD_SQL = """
CREATE OR REPLACE FUNCTION prevent_term_grade_snapshot_tampering()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Table % is append-only. DELETE operations are prohibited.', TG_TABLE_NAME;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.is_current = TRUE AND NEW.is_current = FALSE
           AND (to_jsonb(NEW) - 'is_current') = (to_jsonb(OLD) - 'is_current') THEN
            RETURN NEW;
        ELSE
            RAISE EXCEPTION 'Table % is append-only. Modifying snapshot data is prohibited.', TG_TABLE_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS term_grade_snapshot_prevent_update_delete ON grading_termgradesnapshot;
CREATE TRIGGER term_grade_snapshot_prevent_update_delete
BEFORE UPDATE OR DELETE ON grading_termgradesnapshot
FOR EACH ROW EXECUTE FUNCTION prevent_term_grade_snapshot_tampering();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS term_grade_snapshot_prevent_update_delete ON grading_termgradesnapshot;
DROP FUNCTION IF EXISTS prevent_term_grade_snapshot_tampering();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('grading', '0001_initial'),
    ]

    operations = [
        migrations.RunSQL(FORWARD_SQL, REVERSE_SQL),
    ]

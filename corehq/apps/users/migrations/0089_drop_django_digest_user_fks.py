from django.db import migrations

# django_digest is no longer installed, but its tables remain until a
# later migration drops them. Without the app, Django no longer cascades
# user deletion to those tables, so their foreign keys to auth_user
# would block deleting a user who has rows in them.
DROP_FOREIGN_KEYS = """
DO $$
DECLARE
    fk record;
BEGIN
    FOR fk IN
        SELECT conrelid::regclass AS table_name, conname
        FROM pg_constraint
        WHERE contype = 'f'
          AND conrelid IN (
              to_regclass('django_digest_partialdigest'),
              to_regclass('django_digest_usernonce')
          )
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', fk.table_name, fk.conname);
    END LOOP;
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0088_remove_userreportingmetadatastaging_fcm_token'),
    ]

    operations = [
        migrations.RunSQL(DROP_FOREIGN_KEYS, migrations.RunSQL.noop),
    ]

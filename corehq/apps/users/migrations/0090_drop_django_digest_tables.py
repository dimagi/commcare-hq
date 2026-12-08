from django.db import migrations

# Tables left behind by the django_digest app, which is no longer
# installed. They must not be dropped until no running process has that
# app installed: those processes read and write them on every login.
DROP_TABLES = """
DROP TABLE IF EXISTS django_digest_partialdigest;
DROP TABLE IF EXISTS django_digest_usernonce;
DELETE FROM django_migrations WHERE app = 'django_digest';
"""


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0089_drop_django_digest_user_fks'),
    ]

    operations = [
        migrations.RunSQL(DROP_TABLES, migrations.RunSQL.noop),
    ]

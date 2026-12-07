import importlib

from django.db import migrations

ensure_delegate_schema = importlib.import_module(
    "unicorn_project.training.migrations.0108_delegate_identity"
).ensure_delegate_schema


def fix_postgres_business_id(apps, schema_editor):
    """The first migration added business_id as char(32). Postgres stores employers as uuid."""
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT data_type
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'training_delegate'
              AND column_name = 'business_id'
            """
        )
        row = cursor.fetchone()
        if not row or row[0] == "uuid":
            return
        cursor.execute(
            """
            ALTER TABLE training_delegate
            ALTER COLUMN business_id TYPE uuid
            USING (
                CASE
                    WHEN business_id IS NULL OR btrim(business_id::text) = '' THEN NULL
                    WHEN btrim(business_id::text) ~ '^[0-9a-fA-F]{32}$' THEN (
                        substr(btrim(business_id::text), 1, 8) || '-' ||
                        substr(btrim(business_id::text), 9, 4) || '-' ||
                        substr(btrim(business_id::text), 13, 4) || '-' ||
                        substr(btrim(business_id::text), 17, 4) || '-' ||
                        substr(btrim(business_id::text), 21, 12)
                    )::uuid
                    ELSE btrim(business_id::text)::uuid
                END
            )
            """
        )


def ensure_and_fix(apps, schema_editor):
    ensure_delegate_schema(apps, schema_editor)
    fix_postgres_business_id(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ("training", "0108_delegate_identity"),
    ]

    operations = [
        migrations.RunPython(ensure_and_fix, migrations.RunPython.noop),
    ]

from django.db import migrations, models


def link_by_name_dob_employer(apps, schema_editor):
    Delegate = apps.get_model("training", "Delegate")
    Register = apps.get_model("training", "DelegateRegister")
    groups = {}
    registers = Register.objects.select_related("booking_day__booking")
    for reg in registers:
        business_id = reg.booking_day.booking.business_id
        key = (
            " ".join((reg.name or "").split()).casefold(),
            reg.date_of_birth,
            business_id,
        )
        if not key[0] or not reg.date_of_birth or not business_id:
            continue
        groups.setdefault(key, []).append(reg)

    used = set()
    for (name_key, dob, business_id), group in groups.items():
        chosen = None
        for reg in group:
            if reg.delegate_id and reg.delegate_id not in used:
                chosen = Delegate.objects.filter(pk=reg.delegate_id, merged_into__isnull=True).first()
                if chosen:
                    break
        if chosen is None:
            chosen = Delegate.objects.create(
                name=" ".join(group[0].name.split()),
                date_of_birth=dob,
                business_id=business_id,
            )
            if not chosen.public_id:
                chosen.public_id = f"UNI-{int(chosen.pk):06d}"
                chosen.save(update_fields=["public_id"])
        else:
            Delegate.objects.filter(pk=chosen.pk).update(business_id=business_id)
        used.add(chosen.pk)

        old_ids = {reg.delegate_id for reg in group if reg.delegate_id and reg.delegate_id != chosen.pk}
        for reg in group:
            if reg.delegate_id != chosen.pk:
                reg.delegate_id = chosen.pk
                reg.save(update_fields=["delegate"])
        if old_ids:
            with schema_editor.connection.cursor() as cursor:
                for old_id in old_ids:
                    cursor.execute(
                        "UPDATE training_examattempt SET delegate_id = %s WHERE delegate_id = %s",
                        [chosen.pk, old_id],
                    )
            for old_id in old_ids:
                if not Register.objects.filter(delegate_id=old_id).exists():
                    Delegate.objects.filter(pk=old_id).update(merged_into_id=chosen.pk)


class Migration(migrations.Migration):

    dependencies = [
        ("training", "0107_booking_is_imported"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="Delegate",
                    fields=[
                        ("id", models.AutoField(primary_key=True, serialize=False)),
                        ("public_id", models.CharField(blank=True, db_index=True, max_length=16, null=True, unique=True)),
                        ("name", models.CharField(max_length=100)),
                        ("date_of_birth", models.DateField()),
                        ("needs_review", models.BooleanField(default=False)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                        ("business", models.ForeignKey(blank=True, null=True, on_delete=models.deletion.CASCADE, related_name="delegates", to="training.business")),
                        ("merged_into", models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="merged_from", to="training.delegate")),
                    ],
                    options={"ordering": ["name", "id"]},
                ),
                migrations.AddIndex(
                    model_name="delegate",
                    index=models.Index(fields=["name", "date_of_birth"], name="delegate_name_dob_idx"),
                ),
                migrations.CreateModel(
                    name="DelegateIdentityEvent",
                    fields=[
                        ("id", models.AutoField(primary_key=True, serialize=False)),
                        ("action", models.CharField(max_length=32)),
                        ("reason", models.TextField(blank=True)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("details", models.JSONField(blank=True, default=dict)),
                        ("created_by", models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="delegate_identity_events", to="auth.user")),
                        ("delegate", models.ForeignKey(on_delete=models.deletion.CASCADE, related_name="identity_events", to="training.delegate")),
                        ("other_delegate", models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="identity_events_as_other", to="training.delegate")),
                        ("register", models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="identity_events", to="training.delegateregister")),
                    ],
                    options={"ordering": ["-created_at"]},
                ),
                migrations.AddField(
                    model_name="delegateregister",
                    name="delegate",
                    field=models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="registers", to="training.delegate"),
                ),
            ],
            database_operations=[
                migrations.RunSQL(
                    sql="ALTER TABLE training_delegate ADD COLUMN business_id char(32) NULL;",
                    reverse_sql="ALTER TABLE training_delegate DROP COLUMN business_id;",
                ),
            ],
        ),
        migrations.RunPython(link_by_name_dob_employer, migrations.RunPython.noop),
    ]

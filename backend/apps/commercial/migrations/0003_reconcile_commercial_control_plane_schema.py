from django.db import migrations, models
from django.db.models.fields import NOT_PROVIDED
from django.utils import timezone


R1_COMMERCIAL_MODELS = (
    'CommercialSku',
    'CountryGate',
    'CountryGateTransition',
    'PartyRoleProfile',
    'PartyRoleSnapshot',
    'RateSchedule',
    'QuoteSnapshot',
    'QuoteLine',
)

# Verified legacy constraints from the replaced 2026-10-29 commercial schema that
# directly conflict with R1 model choices, versioning, or superseded columns.
LEGACY_INCOMPATIBLE_CONSTRAINTS = {
    'commercial_commercialsku': (
        'commercial_commercialsku_sku_code_key',   # Replaced by unique_commercial_sku_version (sku_code, version)
        'commercial_sku_family_valid',             # Restricted to old 3-letter codes ('ADV', 'COM', ...)
        'commercial_sku_fee_basis_valid',          # Restricted to old basis names ('FLAT', 'PERCENTAGE', ...)
        'commercial_sku_status_valid',             # Restricted to old statuses ('ACTIVE', 'DEPRECATED', ...)
    ),
    'commercial_partyroleprofile': (
        'commercial_partyroleprofile_profile_code_key',  # Superseded by unique_party_role_profile_version (code, version)
        'role_profile_tax_role_valid',                   # Legacy check on obsolete column tax_collector_role
    ),
    'commercial_rateschedule': (
        'commercial_rateschedule_schedule_code_key',     # Unique constraint on obsolete column schedule_code
        'rate_sched_payer_valid',                        # Restricted to 5 legacy payer roles vs 10 R1 PayerRoleChoices
        'rate_sched_basis_valid',                        # Legacy check on obsolete column rate_basis
        'rate_sched_bp_nonneg',                          # Legacy check on obsolete column rate_basis_points
        'rate_sched_fixed_nonneg',                       # Legacy check on obsolete column fixed_fee_minor_units
        'rate_sched_interval_valid',                     # Legacy check on obsolete valid_from / valid_to
        'rate_sched_min_lte_max',                        # Legacy check on obsolete min/max_fee_minor_units
        'rate_sched_no_temporal_overlap',                # Legacy GIST exclusion on obsolete valid_from / valid_to / is_active
        'commercial_rateschedule_currency_exponent_check',
        'commercial_rateschedule_rate_basis_points_check',
        'commercial_rateschedule_source_rank_check',
    ),
}


def _temp_default_for_field(field):
    if field.has_default():
        return field.default
    if isinstance(field, models.DateTimeField):
        return timezone.now
    if isinstance(field, models.BooleanField):
        return False
    if isinstance(field, (models.IntegerField, models.PositiveIntegerField, models.PositiveSmallIntegerField, models.BigIntegerField)):
        return 0
    return ''


def _get_pg_column_meta(cursor, table_name):
    cursor.execute(
        """
        SELECT column_name, data_type, character_maximum_length, is_nullable
        FROM information_schema.columns
        WHERE table_schema = ANY (current_schemas(false))
          AND table_name = %s
        """,
        [table_name],
    )
    return {
        row[0]: {
            'data_type': row[1],
            'max_length': row[2],
            'is_nullable': row[3],
        }
        for row in cursor.fetchall()
    }


def _has_plain_btree_index(cursor, table_name, column_name):
    """Returns True if a single-column non-pattern_ops index already covers column_name."""
    cursor.execute(
        """
        SELECT indexdef
        FROM pg_indexes
        WHERE schemaname = ANY (current_schemas(false))
          AND tablename = %s
        """,
        [table_name],
    )
    target_suffix = f"({column_name})"
    quoted_suffix = f'("{column_name}")'
    for (indexdef,) in cursor.fetchall():
        lowered = indexdef.lower()
        if 'varchar_pattern_ops' in lowered or 'using gist' in lowered:
            continue
        compact = indexdef.replace(' ', '')
        if compact.endswith(target_suffix) or compact.endswith(quoted_suffix):
            return True
    return False


def reconcile_commercial_schema(apps, schema_editor):
    """Non-destructively reconciles R1 commercial tables/columns/constraints on drifted DBs.

    Historical context: commit e711a1a replaced commercial/migrations/0001..0005 with
    R1 0001_initial reusing the same migration name, causing DBs that already had the
    2026-10-29 commercial.0001_initial row recorded in django_migrations to skip
    creating CountryGate and companion R1 tables while leaving legacy constraints on
    commercial_commercialsku, commercial_partyroleprofile, and commercial_rateschedule.
    """
    conn = schema_editor.connection
    existing_tables = set(conn.introspection.table_names())
    qn = schema_editor.quote_name

    for model_name in R1_COMMERCIAL_MODELS:
        model = apps.get_model('commercial', model_name)
        table_name = model._meta.db_table

        if table_name not in existing_tables:
            schema_editor.create_model(model)
            existing_tables.add(table_name)
            continue

        with conn.cursor() as cursor:
            desc = conn.introspection.get_table_description(cursor, table_name)
            pg_cols = _get_pg_column_meta(cursor, table_name) if conn.vendor == 'postgresql' else {}
            constraints = conn.introspection.get_constraints(cursor, table_name)

        existing_cols = {col.name: col for col in desc}
        r1_fields_by_col = {f.column: f for f in model._meta.local_fields}
        r1_cols = set(r1_fields_by_col.keys())

        # 1. Drop only verified legacy incompatible constraints (never PKs or active R1 FKs)
        if conn.vendor == 'postgresql':
            for legacy_con in LEGACY_INCOMPATIBLE_CONSTRAINTS.get(table_name, ()):
                if legacy_con in constraints:
                    schema_editor.execute(
                        f"ALTER TABLE {qn(table_name)} DROP CONSTRAINT IF EXISTS {qn(legacy_con)}"
                    )

        # 2. Relax NOT NULL on obsolete 2026-10-29 columns without dropping columns or tables
        if conn.vendor == 'postgresql':
            for col_name, col_info in existing_cols.items():
                if col_name not in r1_cols and not getattr(col_info, 'null_ok', True):
                    schema_editor.execute(
                        f"ALTER TABLE {qn(table_name)} ALTER COLUMN {qn(col_name)} DROP NOT NULL"
                    )

        # 3. Widen narrow existing columns or relax nullability where R1 requires it
        if conn.vendor == 'postgresql':
            for col_name, field in r1_fields_by_col.items():
                meta = pg_cols.get(col_name)
                if not meta:
                    continue
                if isinstance(field, models.CharField) and field.max_length and meta['max_length'] is not None:
                    if meta['max_length'] < field.max_length:
                        schema_editor.execute(
                            f"ALTER TABLE {qn(table_name)} ALTER COLUMN {qn(col_name)} TYPE varchar({int(field.max_length)})"
                        )
                if field.null and meta['is_nullable'] == 'NO':
                    schema_editor.execute(
                        f"ALTER TABLE {qn(table_name)} ALTER COLUMN {qn(col_name)} DROP NOT NULL"
                    )

        # 4. Add missing R1 columns safely
        for field in model._meta.local_fields:
            if field.column in existing_cols:
                continue
            orig_default = field.default
            restore_default = False
            try:
                if not field.null and field.default is NOT_PROVIDED:
                    field.default = _temp_default_for_field(field)
                    restore_default = True
                schema_editor.add_field(model, field)
            finally:
                if restore_default:
                    field.default = orig_default

        # 5. Add missing R1 constraints, Meta.indexes, and field-level btree indexes idempotently
        if conn.vendor == 'postgresql':
            with conn.cursor() as cursor:
                constraints = conn.introspection.get_constraints(cursor, table_name)
                cursor.execute(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE schemaname = ANY (current_schemas(false))
                      AND tablename = %s
                    """,
                    [table_name],
                )
                existing_index_names = {row[0] for row in cursor.fetchall()}

            for constraint in model._meta.constraints:
                if constraint.name not in constraints:
                    schema_editor.add_constraint(model, constraint)

            for index in model._meta.indexes:
                if not index.name:
                    index.set_name_with_model(model)
                if index.name not in existing_index_names and index.name not in constraints:
                    schema_editor.add_index(model, index)
                    existing_index_names.add(index.name)

            with conn.cursor() as cursor:
                for field in model._meta.local_fields:
                    # Newly added columns already have their db_index / FK indexes queued via add_field().
                    if field.column not in existing_cols:
                        continue
                    needs_index = bool(getattr(field, 'db_index', False) or field.is_relation)
                    if not needs_index or field.primary_key or field.unique:
                        continue
                    if not _has_plain_btree_index(cursor, table_name, field.column):
                        idx = models.Index(fields=[field.name])
                        idx.set_name_with_model(model)
                        if idx.name not in existing_index_names:
                            schema_editor.add_index(model, idx)
                            existing_index_names.add(idx.name)


class Migration(migrations.Migration):

    dependencies = [
        ('commercial', '0002_seed_commercial_permissions'),
    ]

    operations = [
        migrations.RunPython(reconcile_commercial_schema, migrations.RunPython.noop),
    ]

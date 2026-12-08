"""Batch the reviewed database schema in dependency order."""

from infrastructure.stages.database.order import implementation_groups


def table_batches(schema, max_tables=6, max_fields=100):
    """Pack dependency components without splitting a cycle or assuming domain names."""
    result, batch, fields = [], [], 0
    for group in implementation_groups(schema):
        count = sum(len(schema['entities'][name]['fields']) for name in group)
        if batch and (len(batch) + len(group) > max_tables or fields + count > max_fields):
            result.append(batch)
            batch, fields = [], 0
        batch.extend(group)
        fields += count
    if batch:
        result.append(batch)
    return result

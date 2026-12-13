"""Explicit obligation records and resolvable database symbols."""


def normalize_record(record):
    if not isinstance(record, dict) or not {'read', 'write'} <= record.keys():
        raise ValueError('An obligation record must explicitly contain read and write arrays')
    result = {}
    for mode in ('read', 'write'):
        values = record[mode]
        if not isinstance(values, list) or any(not isinstance(v, str) or v != v.strip() or
                                               v.count('.') != 1 or not all(v.split('.')) for v in values):
            raise ValueError(f'{mode} must be an array of qualified DB field strings')
        result[mode] = sorted(set(values))
    if 'observation_read' in record:
        values=record['observation_read']
        if not isinstance(values,list) or any(not isinstance(value,str) for value in values):
            raise ValueError('observation_read must be an array of qualified DB field strings')
        result['observation_read']=sorted(set(values))
    return result


def normalize_inference(result, step_ids):
    steps = result.get("steps")
    if not isinstance(steps, dict) or set(steps) != set(step_ids):
        actual = set(steps) if isinstance(steps, dict) else set()
        raise ValueError(f"step_obligations must map exact step IDs to read/write arrays. "
                         f"Missing {sorted(set(step_ids)-actual)}, unknown {sorted(actual-set(step_ids))}")
    for sid, record in steps.items():
        if not isinstance(record, dict) or set(record) - {"read", "write", "observation_read"}:
            raise ValueError(f"{sid}: expected read and write arrays")
    inferred = {'requirement': normalize_record(result['requirement']),
        'steps': {sid: normalize_record(result['steps'][sid]) for sid in step_ids}}
    for sid, step in inferred['steps'].items():
        for mode in ('read', 'write'):
            outside = sorted(set(step[mode]) - set(inferred['requirement'][mode]))
            if outside:
                raise ValueError(f'{sid} has {mode} effects outside its own requirement: {outside}. '
                    'Review the requirement and scenario together. Exclude Given setup effects; '
                    'include all real scenario effects in the requirement. Do not add fields blindly.')
        outside = set(step.get('observation_read',[])) - set(inferred['requirement']['read']) - set(inferred['requirement'].get('observation_read',[]))
        if outside:
            raise ValueError(f'{sid} has acceptance observations outside its requirement: {sorted(outside)}')
    return inferred


def normalize_obligations(value, tree):
    return {kind: {key: normalize_record(value[kind][key]) for key in expected}
        for kind, expected in (('requirements', tree.requirements), ('steps', tree.steps))}


def check_symbols(records, schema):
    """Validate declared fields, without claiming that code implements these effects."""
    from infrastructure.stages.database.schema import check_related_fields
    for record in records:
        normalized = normalize_record(record)
        check_related_fields(schema, normalized['read'] + normalized['write'] + normalized.get('observation_read',[]))

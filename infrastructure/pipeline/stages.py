"""Execution-ordered stages, historical CLI aliases and equivalent checkpoints."""

STAGE_DESCRIPTIONS = {
    'project_initialization': 'Initialize project, parse requirements and compress referenced images',
    'build_database': 'Design the complete database from ER and all requirements, implement DDL and startup data',
    'design_backend': 'Design backend API primitives with obligation-based verification',
    'implement_backend': 'Implement backend code from primitives and verify compilation',
    'build_frontend': 'Design UI/components, implement and accept using supplied requirement tests',
}

STAGE_SHORT_NAMES = dict(zip(STAGE_DESCRIPTIONS,
    ('Init', 'Database', 'Backend Design', 'Backend Impl', 'Frontend')))

# Names remain accepted at the CLI; only the names above are published in new reports.
STAGE_ALIASES = {
    '00_project_initialization': 'project_initialization',
    '01_explore_requirement': 'project_initialization',
    'read_requirements': 'project_initialization',
    'build_db_schema': 'build_database',
    'implement_db': 'build_database',
    'correct_db': 'build_database',
    '02_build_db_schema': 'build_database',
    '03_infer_db_obligations': 'build_database',
    'analyze_db_requirements': 'build_database',
    '04_implement_db': 'build_database',
    '05_build_backend': 'design_backend',
    '06_implement_backend': 'implement_backend',
    '02_design_backend_foundation': 'design_backend',
    '05_design_backend_joint': 'design_backend',
    '05_design_backend_apis': 'design_backend',
    '06_implement_backend_tdd': 'implement_backend',
    'build_backend': 'design_backend',  # Old unified stage maps to design
    '06_build_frontend': 'build_frontend',
    '07_build_frontend': 'build_frontend',
    '07_design_frontend_joint': 'build_frontend',
    '07_design_ui': 'build_frontend',
    '08_implement_ui': 'build_frontend',
    '09_design_frontend_triggers': 'build_frontend',
    '10_implement_frontend_joint': 'build_frontend',
    '10_implement_frontend_tdd': 'build_frontend',
}

# Design-only historical checkpoints cannot stand in for completed implementation.
CHECKPOINT_NAMES = {
    'project_initialization': ('project_initialization', '00_project_initialization'),
    'build_database': ('build_database', 'correct_db'),
    'design_backend': ('design_backend', '05_design_backend'),
    'implement_backend': ('implement_backend', '06_implement_backend', '06_implement_backend_tdd'),
    'build_frontend': ('build_frontend', '06_build_frontend', '07_build_frontend',
        '10_implement_frontend_joint', '10_implement_frontend_tdd'),
}


def canonical_stage(name):
    return STAGE_ALIASES.get(name, name)

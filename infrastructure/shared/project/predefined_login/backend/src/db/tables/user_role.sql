CREATE TABLE IF NOT EXISTS user_role (
  id TEXT PRIMARY KEY NOT NULL,
  user_id TEXT NOT NULL REFERENCES user(id),
  role TEXT NOT NULL,
  unit TEXT,
  UNIQUE (user_id, role, unit)
);

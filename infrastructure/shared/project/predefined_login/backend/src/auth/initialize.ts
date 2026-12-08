import type Database from 'better-sqlite3';
import { createHash } from 'node:crypto';
import { bootstrapAccounts } from './bootstrap.js';
import { hashPassword } from './password.js';

export function initializeAuth(connection: Database.Database): void {
  // Tables must already be created by the canonical schema loader. No implicit fallback tables.
  const insert = connection.prepare('INSERT INTO user (id, username, password_hash, display_name, created_at, is_active) VALUES (?, ?, ?, ?, ?, 1) ON CONFLICT(username) DO NOTHING');
  const insertRole = connection.prepare('INSERT INTO user_role (id, user_id, role, unit) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING');
  const accountId = connection.prepare('SELECT id FROM user WHERE username = ?');
  const initial = [...bootstrapAccounts];
  const username = process.env.AUTH_BOOTSTRAP_USERNAME?.trim();
  const password = process.env.AUTH_BOOTSTRAP_PASSWORD;
  if (!initial.length && username && password && username.length<=256 && password.length<=1024)
    initial.push({id:'auth_'+createHash('sha256').update(username).digest('hex').slice(0,24),username,
      displayName:username,passwordHash:hashPassword(password),bindings:[],source_refs:[]});
  const now = new Date().toISOString();
  for (const account of initial) {
    insert.run(account.id, account.username, account.passwordHash, account.displayName, now);
    const row = accountId.get(account.username) as { id: string };
    for (const value of account.bindings) {
      const binding = typeof value === 'string' ? { role: value } : value;
      if (!binding || typeof binding !== 'object' || !('role' in binding) || typeof binding.role !== 'string') continue;
      const unit = 'unit' in binding && typeof binding.unit === 'string' ? binding.unit : null;
      const roleId = createHash('sha256').update(JSON.stringify([row.id, binding.role, unit])).digest('hex');
      insertRole.run(roleId, row.id, binding.role, unit);
    }
  }
  connection.prepare('DELETE FROM user_session WHERE expires_at <= ?').run(now);
}

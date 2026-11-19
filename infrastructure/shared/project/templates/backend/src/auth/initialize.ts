import type Database from 'better-sqlite3';
import { createHash } from 'node:crypto';
import { bootstrapAccounts } from './bootstrap.js';
import { hashPassword } from './password.js';

export function initializeAuth(connection: Database.Database): void {
  // Tables must already be created by the canonical schema loader. No implicit fallback tables.
  const insert = connection.prepare('INSERT INTO auth_account (id, username, display_name, password_hash, bindings_json, enabled, created_at) VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT(username) DO NOTHING');
  const initial = [...bootstrapAccounts];
  const username = process.env.AUTH_BOOTSTRAP_USERNAME?.trim();
  const password = process.env.AUTH_BOOTSTRAP_PASSWORD;
  if (!initial.length && username && password && username.length<=256 && password.length<=1024)
    initial.push({id:'auth_'+createHash('sha256').update(username).digest('hex').slice(0,24),username,
      displayName:username,passwordHash:hashPassword(password),bindings:[]});
  for (const account of initial)
    insert.run(account.id, account.username, account.displayName, account.passwordHash, JSON.stringify(account.bindings), Date.now());
  connection.prepare('DELETE FROM auth_session WHERE expires_at <= ?').run(Date.now());
}

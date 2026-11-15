// Editable authentication reference. Adapt persistence, principal and session behavior to source requirements.
import type Database from 'better-sqlite3';
import type { Express, Request, Response, RequestHandler } from 'express';
import { createHash, randomBytes, scryptSync, timingSafeEqual } from 'node:crypto';
import { bootstrapAccounts } from './bootstrap.js';

const COOKIE = 'app_session';
const MAX_AGE = 8 * 60 * 60 * 1000;
export interface Principal {
  id: string; username: string; displayName: string; roles: string[]; bindings: unknown[];
}
export interface AuthContext { user: Principal; csrfToken: string; tokenHash: string }
interface AccountRow { id: string; username: string; display_name: string; password_hash: string; bindings_json: string; enabled: number }
const tokenHash = (token: string) => createHash('sha256').update(token).digest('hex');

export function hashPassword(password: string): string {
  const salt = randomBytes(16);
  return `scrypt$${salt.toString('hex')}$${scryptSync(password, salt, 64).toString('hex')}`;
}
function verifyPassword(password: string, value: string): boolean {
  const [algorithm, salt, hash, ...extra] = value.split('$');
  if (algorithm !== 'scrypt' || !/^[a-f0-9]{32}$/i.test(salt ?? '') || !/^[a-f0-9]{128}$/i.test(hash ?? '') || extra.length) return false;
  return timingSafeEqual(scryptSync(password, Buffer.from(salt, 'hex'), 64), Buffer.from(hash, 'hex'));
}
function principal(row: AccountRow): Principal {
  const bindings: unknown[] = JSON.parse(row.bindings_json);
  const roles = bindings.flatMap(binding => typeof binding === 'string' ? [binding] :
    binding && typeof binding === 'object' && 'role' in binding && typeof binding.role === 'string' ? [binding.role] : []);
  return { id: row.id, username: row.username, displayName: row.display_name, roles: [...new Set(roles)], bindings };
}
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
function cookieToken(request: Request): string | undefined {
  const pair = (request.headers.cookie ?? '').split(';').map(value => value.trim()).find(value => value.startsWith(COOKIE+'='));
  if (!pair) return undefined;
  try { return decodeURIComponent(pair.slice(COOKIE.length+1)); } catch { return undefined; }
}
export function resolveSession(connection: Database.Database, request: Request): AuthContext | null {
  const token = cookieToken(request);
  if (!token) return null;
  const session = connection.prepare('SELECT account_id, csrf_token FROM auth_session WHERE token_hash = ? AND expires_at > ?')
    .get(tokenHash(token), Date.now()) as {account_id: string; csrf_token: string} | undefined;
  if (!session) return null;
  const account = connection.prepare('SELECT * FROM auth_account WHERE id = ? AND enabled = 1').get(session.account_id) as AccountRow | undefined;
  return account ? {user: principal(account), csrfToken: session.csrf_token, tokenHash: tokenHash(token)} : null;
}
function sameOrigin(request: Request): boolean {
  const origin = request.get('origin');
  if (!origin) return true;
  try { return new URL(origin).host === request.get('host'); } catch { return false; }
}
export function requireSession(connection: Database.Database): RequestHandler {
  return (request, response, next) => {
    const auth = resolveSession(connection,request);
    if (!auth) { response.status(401).json({error:'UNAUTHENTICATED'}); return; }
    if (!['GET','HEAD','OPTIONS'].includes(request.method) && (!sameOrigin(request) || request.get('x-csrf-token') !== auth.csrfToken)) {
      response.status(403).json({error:'CSRF_REJECTED'}); return;
    }
    response.locals.auth = auth;
    next();
  };
}
/** Trusted identity only; resolve required business profiles/memberships explicitly. */
export function authenticatedPrincipal(response: Response): Principal {
  const auth = response.locals.auth as AuthContext | undefined;
  if (!auth) throw new Error('Call requireSession before accessing authenticatedPrincipal');
  return auth.user;
}
export function registerAuthRoutes(app: Express, connection: Database.Database): void {
  app.use('/api/auth', (_request,response,next) => { response.setHeader('Cache-Control','no-store'); next(); });
  app.post('/api/auth/login', (request, response) => {
    response.setHeader('Cache-Control','no-store');
    if (!sameOrigin(request)) { response.status(403).json({error:'ORIGIN_REJECTED'}); return; }
    const {username,password} = request.body ?? {};
    if (typeof username !== 'string' || typeof password !== 'string' || !username.trim() || !password || username.length>256 || password.length>1024) {
      response.status(400).json({error:'INVALID_CREDENTIALS'}); return;
    }
    const row = connection.prepare('SELECT * FROM auth_account WHERE username = ?').get(username.trim()) as AccountRow | undefined;
    if (!row || !row.enabled || !verifyPassword(password,row.password_hash)) {
      response.status(401).json({error:'INVALID_CREDENTIALS'}); return;
    }
    const token = randomBytes(32).toString('hex');
    const csrfToken = randomBytes(32).toString('hex');
    const previous = cookieToken(request);
    connection.transaction(() => {
      if (previous) connection.prepare('DELETE FROM auth_session WHERE token_hash = ?').run(tokenHash(previous));
      connection.prepare('INSERT INTO auth_session (token_hash, account_id, csrf_token, created_at, expires_at) VALUES (?, ?, ?, ?, ?)')
        .run(tokenHash(token),row.id,csrfToken,Date.now(),Date.now()+MAX_AGE);
    })();
    response.cookie(COOKIE,token,{httpOnly:true,sameSite:'lax',secure:request.secure || process.env.AUTH_COOKIE_SECURE==='true',path:'/',maxAge:MAX_AGE});
    response.json({user:principal(row),csrfToken});
  });
  app.get('/api/auth/me', requireSession(connection), (_request,response) => {
    response.setHeader('Cache-Control','no-store');
    const auth = response.locals.auth as AuthContext;
    response.json({user:auth.user,csrfToken:auth.csrfToken});
  });
  app.post('/api/auth/logout', requireSession(connection), (_request,response) => {
    const auth = response.locals.auth as AuthContext;
    connection.prepare('DELETE FROM auth_session WHERE token_hash = ?').run(auth.tokenHash);
    response.clearCookie(COOKIE,{httpOnly:true,sameSite:'lax',path:'/'});
    response.json({loggedOut:true});
  });
}

// Editable authentication reference. Adapt persistence, principal and session behavior to source requirements.
import type Database from 'better-sqlite3';
import type { Express, Request, Response, RequestHandler } from 'express';
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { verifyPassword } from './password.js';
export { hashPassword } from './password.js';

export const SESSION_COOKIE = 'app_session';
export const SESSION_MAX_AGE_MS = 8 * 60 * 60 * 1000;
export interface Principal {
  id: string; username: string; displayName: string; roles: string[]; bindings: unknown[];
}
export interface AuthContext { user: Principal; csrfToken: string; tokenHash: string }
interface PrincipalRow { id: string; username: string; display_name: string | null }
interface AccountRow extends PrincipalRow { password_hash: string; is_active: number }
interface RoleBinding { role: string; unit: string | null }
export const hashSessionToken = (token: string) => createHash('sha256').update(token).digest('hex');
export const csrfTokenFor = (hash: string) => createHash('sha256').update('csrf:' + hash).digest('hex');

function principal(connection: Database.Database, row: PrincipalRow): Principal {
  const bindings = connection.prepare('SELECT role, unit FROM user_role WHERE user_id = ?').all(row.id) as RoleBinding[];
  return { id: row.id, username: row.username, displayName: row.display_name ?? row.username,
    roles: [...new Set(bindings.map(binding => binding.role))], bindings };
}
function cookieToken(request: Request): string | undefined {
  const pair = (request.headers.cookie ?? '').split(';').map(value => value.trim()).find(value => value.startsWith(SESSION_COOKIE+'='));
  if (!pair) return undefined;
  try { return decodeURIComponent(pair.slice(SESSION_COOKIE.length+1)); } catch { return undefined; }
}
export function resolveSession(connection: Database.Database, request: Request): AuthContext | null {
  const token = cookieToken(request);
  if (!token) return null;
  const tokenHash = hashSessionToken(token);
  const session = connection.prepare('SELECT user_id FROM user_session WHERE token = ? AND expires_at > ?')
    .get(tokenHash, new Date().toISOString()) as {user_id: string} | undefined;
  if (!session) return null;
  const account = connection.prepare('SELECT id, username, display_name FROM user WHERE id = ? AND is_active = 1')
    .get(session.user_id) as PrincipalRow | undefined;
  return account ? {user: principal(connection, account), csrfToken: csrfTokenFor(tokenHash), tokenHash} : null;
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
    const row = connection.prepare('SELECT id, username, display_name, password_hash, is_active FROM user WHERE username = ?')
      .get(username.trim()) as AccountRow | undefined;
    if (!row || !row.is_active || !verifyPassword(password,row.password_hash)) {
      response.status(401).json({error:'INVALID_CREDENTIALS'}); return;
    }
    const token = randomBytes(32).toString('hex');
    const tokenHash = hashSessionToken(token);
    const csrfToken = csrfTokenFor(tokenHash);
    const previous = cookieToken(request);
    connection.transaction(() => {
      if (previous) connection.prepare('DELETE FROM user_session WHERE token = ?').run(hashSessionToken(previous));
      connection.prepare('INSERT INTO user_session (id, user_id, token, created_at, expires_at) VALUES (?, ?, ?, ?, ?)')
        .run(randomUUID(), row.id, tokenHash, new Date().toISOString(), new Date(Date.now()+SESSION_MAX_AGE_MS).toISOString());
    })();
    response.cookie(SESSION_COOKIE,token,{httpOnly:true,sameSite:'lax',secure:request.secure || process.env.AUTH_COOKIE_SECURE==='true',path:'/',maxAge:SESSION_MAX_AGE_MS});
    response.json({user:principal(connection,row),csrfToken});
  });
  app.get('/api/auth/me', requireSession(connection), (_request,response) => {
    response.setHeader('Cache-Control','no-store');
    const auth = response.locals.auth as AuthContext;
    response.json({user:auth.user,csrfToken:auth.csrfToken});
  });
  app.post('/api/auth/logout', requireSession(connection), (_request,response) => {
    const auth = response.locals.auth as AuthContext;
    connection.prepare('DELETE FROM user_session WHERE token = ?').run(auth.tokenHash);
    response.clearCookie(SESSION_COOKIE,{httpOnly:true,sameSite:'lax',path:'/'});
    response.json({loggedOut:true});
  });
}

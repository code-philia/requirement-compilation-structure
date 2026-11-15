// Application-owned public endpoints, only where source explicitly requires unauthenticated access.
// The initial login/me/logout routes are mounted in app.ts; adapt their interfaces together. Business routes normally belong in api/.
import type { Express } from 'express';
import type Database from 'better-sqlite3';
export function registerPublicApis(_app: Express, _connection: Database.Database): void {}

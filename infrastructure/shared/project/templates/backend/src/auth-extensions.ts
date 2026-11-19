// Application-owned public endpoints, only where source explicitly requires unauthenticated access.
// The initial login/me/logout routes are mounted in app.ts; adapt their interfaces together. Business routes normally belong in api/.
// app.ts mounts this BEFORE the business session guard. Add only source-required public
// endpoints here (registration/public content/etc.). Do not move protected handlers here.
import type { Express } from 'express';
import type Database from 'better-sqlite3';
export function registerPublicApis(_app: Express, _connection: Database.Database): void {}

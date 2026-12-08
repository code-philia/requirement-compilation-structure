// Application-owned public pages (e.g. source-required registration).
// Coordinate changes with ApplicationRoot; avoid accidental bypasses and redirect loops.
import type { RouteObject } from 'react-router-dom';
export const publicRoutes: RouteObject[] = [];

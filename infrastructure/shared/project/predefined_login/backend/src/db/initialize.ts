import type Database from "better-sqlite3";
import { readFileSync } from "node:fs";
import { seedDatabase } from "./seed.js";
import { initializeAuth } from "../auth/initialize.js";

// Step 05 replaces this ordered list with the published SQL filenames.
export const tableFiles: readonly string[] = ["user.sql", "user_role.sql", "user_session.sql"];

export function initializeDatabase(connection: Database.Database): void {
  connection.pragma("foreign_keys = ON");
  connection.transaction(() => {
    for (const filename of tableFiles) {
      try {
        connection.exec(readFileSync(new URL(`./tables/${filename}`, import.meta.url), "utf8"));
      } catch (cause) {
        throw new Error(`Database initialization failed for ${filename}`, { cause });
      }
    }
    // Adapt this bootstrap to the selected canonical auth schema, or remove it for a public app.
    initializeAuth(connection);
    try {
      seedDatabase(connection);
    } catch (cause) {
      throw new Error("Database startup data initialization failed in db/seed.ts", { cause });
    }
    if (connection.prepare("PRAGMA foreign_key_check").all().length) throw new Error("Foreign-key validation failed");
  })();
}

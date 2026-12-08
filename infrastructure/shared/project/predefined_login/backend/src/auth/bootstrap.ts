// Editable initial bootstrap. Initialization fills hashed source accounts; no default plaintext credential.
export const bootstrapAccounts: readonly {
  id: string; username: string; displayName: string; passwordHash: string; bindings: unknown[]; source_refs: string[];
}[] = [];

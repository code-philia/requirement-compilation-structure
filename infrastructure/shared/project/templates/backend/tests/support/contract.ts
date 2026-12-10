// Compiler-owned HTTP boundary shared by freely authored contract tests.
import assert from "node:assert/strict";
import { scryptSync } from "node:crypto";
import { readFileSync } from "node:fs";
import type { TestContext } from "node:test";
import Database from "better-sqlite3";
import type { HttpSession, TestAccount } from "./helpers.js";

interface Schema {
  type?: string | string[];
  properties?: Record<string, Schema>;
  required?: string[];
  items?: Schema;
  additionalProperties?: boolean | Schema;
  enum?: unknown[];
  const?: unknown;
  allOf?: Schema[];
  anyOf?: Schema[];
  oneOf?: Schema[];
}

interface Endpoint { method: string; path: string; response: Schema }
interface RequestOptions {
  status: number;
  params?: Record<string, string | number>;
  query?: Record<string, string | number | boolean | (string | number | boolean)[]>;
  headers?: HeadersInit;
  body?: unknown;
  rawBody?: BodyInit;
  session?: HttpSession;
}

function schemaError(value: unknown, schema: Schema, path = "body"): string | undefined {
  const kind = value === null ? "null" : Array.isArray(value) ? "array" : typeof value;
  const types = typeof schema.type === "string" ? [schema.type] : schema.type;
  if (types && !types.includes(kind) && !(types.includes("integer") && Number.isInteger(value)))
    return `${path}: expected ${types.join(" or ")}, got ${kind}`;
  if (schema.enum && !schema.enum.some(entry => JSON.stringify(entry) === JSON.stringify(value)))
    return `${path}: value outside enum`;
  if ("const" in schema && JSON.stringify(schema.const) !== JSON.stringify(value))
    return `${path}: value differs from const`;
  if (schema.anyOf && !schema.anyOf.some(part => !schemaError(value, part, path)))
    return `${path}: no anyOf variant matched`;
  if (schema.oneOf && schema.oneOf.filter(part => !schemaError(value, part, path)).length !== 1)
    return `${path}: expected exactly one oneOf variant`;
  for (const part of schema.allOf ?? []) {
    const error = schemaError(value, part, path);
    if (error) return error;
  }
  if (Array.isArray(value) && schema.items) {
    for (const [index, item] of value.entries()) {
      const error = schemaError(item, schema.items, `${path}[${index}]`);
      if (error) return error;
    }
  }
  if (kind === "object") {
    const record = value as Record<string, unknown>;
    for (const key of schema.required ?? []) {
      if (!Object.hasOwn(record, key)) return `${path}.${key}: required field missing`;
    }
    for (const [key, item] of Object.entries(record)) {
      const property = schema.properties && Object.hasOwn(schema.properties, key) ? schema.properties[key] : undefined;
      if (!property && schema.additionalProperties === false) return `${path}.${key}: unexpected field`;
      const rule = property ?? (typeof schema.additionalProperties === "object" ? schema.additionalProperties : undefined);
      if (rule) {
        const error = schemaError(item, rule, `${path}.${key}`);
        if (error) return error;
      }
    }
  }
}

export function fixturePasswordHash(password: string): string {
  const salt = "00112233445566778899aabbccddeeff";
  const hash = scryptSync(password, Buffer.from(salt, "hex"), 64).toString("hex");
  return `scrypt$${salt}$${hash}`;
}

export function createContractTest(t: TestContext, testURL: string) {
  const filename = process.env.ARC_API_DB_FILE;
  const baseURL = process.env.ARC_API_BASE_URL;
  assert.ok(filename && baseURL, "Run this suite with the compiler HTTP test runner");
  const origin = new URL(baseURL);
  const { apis } = JSON.parse(readFileSync(new URL("contract.json", testURL), "utf8")) as {
    apis: Record<string, Endpoint>;
  };
  const database = new Database(filename, { fileMustExist: true });
  t.after(() => database.close());
  database.pragma("foreign_keys = ON");

  function account(username?: string): TestAccount {
    const credentials = JSON.parse(process.env.ARC_API_ACCOUNTS ?? "{}") as {
      bootstrap?: TestAccount; source?: TestAccount[];
    };
    const selected = username ? credentials.source?.find(item => item.username === username) : credentials.bootstrap;
    assert.ok(selected, `ARC_TEST_INPUT: no runtime account for ${username ?? "bootstrap"}`);
    return selected;
  }

  async function request(apiId: string, options: RequestOptions) {
    assert.ok(Object.hasOwn(apis, apiId), `ARC_TEST_INPUT: unknown API primitive ${apiId}`);
    assert.ok(Number.isInteger(options.status) && options.status >= 200 && options.status < 600,
      `ARC_TEST_INPUT: ${apiId}: provide an expected HTTP status`);
    const { method, path, response: schema } = apis[apiId];
    const separator = path.indexOf("?");
    const pathname = separator === -1 ? path : path.slice(0, separator);
    const query = separator === -1 ? "" : path.slice(separator);
    const resolved = pathname.replace(/\{([\w-]+)\}|:([\w-]+)/g, (_match, brace, colon) => {
      const key = brace ?? colon;
      const value = options.params?.[key];
      assert.ok(value !== undefined && !["", ".", ".."].includes(String(value)),
        `ARC_TEST_INPUT: ${apiId}: missing or invalid path parameter ${key}`);
      return encodeURIComponent(value);
    });
    const url = new URL(resolved + query, origin);
    assert.equal(url.origin, origin.origin, `ARC_TEST_INPUT: ${apiId}: request must stay on the test server`);
    for (const [key, values] of Object.entries(options.query ?? {})) {
      url.searchParams.delete(key);
      for (const value of Array.isArray(values) ? values : [values]) url.searchParams.append(key, String(value));
    }
    const headers = new Headers(options.headers);
    if (options.session) {
      headers.set("Cookie", options.session.cookie);
      if (options.session.csrfToken) headers.set("X-CSRF-Token", options.session.csrfToken);
    }
    let rawBody = options.rawBody;
    if (options.body !== undefined) {
      assert.equal(rawBody, undefined, `ARC_TEST_INPUT: ${apiId}: choose body or rawBody`);
      headers.set("Content-Type", "application/json");
      rawBody = JSON.stringify(options.body);
    }
    const response = await fetch(url, { method, headers, body: rawBody, redirect: "manual", signal: AbortSignal.timeout(15000) });
    assert.equal(response.status, options.status, `ARC_HTTP_STATUS: ${apiId}: ${method} ${url.pathname}`);
    const contentType = response.headers.get("content-type") ?? "";
    const isJson = /(?:\/json|\+json)(?:\s*;|$)/i.test(contentType);
    let body: unknown;
    if (isJson && method !== "HEAD" && ![204, 205, 304].includes(response.status)) {
      try { body = await response.clone().json(); }
      catch { assert.fail(`ARC_HTTP_RESPONSE: ${apiId}: invalid JSON response`); }
    }
    if (response.ok && method !== "HEAD" && ![204, 205].includes(response.status)) {
      const hasSchema = schema.type || schema.properties || schema.required || schema.items || schema.enum ||
        schema.allOf || schema.anyOf || schema.oneOf || "const" in schema;
      if (hasSchema) {
        assert.ok(isJson || schema.type === "string", `ARC_HTTP_RESPONSE: ${apiId}: expected JSON response`);
        const value = isJson ? body : await response.clone().text();
        const error = schemaError(value, schema);
        assert.equal(error, undefined, `ARC_HTTP_RESPONSE: ${apiId}: ${error}`);
      }
    }
    if (response.status >= 200 && response.status < 400) t.diagnostic(`ARC_API_COVERED ${JSON.stringify(apiId)}`);
    return { response, body };
  }

  return { database, baseURL, account, request };
}

/** No other company's name may ship as a default in this product.
 *
 *  CreateSequenceModal used to prefill the sequence name with one agency's
 *  brand and end every default step with that agency's signature, for EVERY
 *  account. With automatic enrolment one tick + Create would have emailed a
 *  different client's prospects under that name. This scans the shipped
 *  source (everything under src/ except the tests) for the name. */
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const SRC = path.resolve(__dirname, "..");
const TESTS = path.resolve(__dirname);
// Built from parts so this file is not itself a match if the scan is widened.
const FORBIDDEN = new RegExp(["top", "line"].join(""), "i");

function sourceFiles(dir: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (full === TESTS) continue;
    if (statSync(full).isDirectory()) found.push(...sourceFiles(full));
    else if (/\.(tsx?|jsx?|json|mdx?|css|html)$/.test(entry)) found.push(full);
  }
  return found;
}

describe("no other company's brand in shipped source", () => {
  it("really scans the source tree", () => {
    const files = sourceFiles(SRC);
    expect(files.length).toBeGreaterThan(100);
    expect(files.some((f) => f.endsWith("CreateSequenceModal.tsx"))).toBe(true);
  });

  it("the agency name appears nowhere outside the tests", () => {
    const hits = sourceFiles(SRC)
      .filter((file) => FORBIDDEN.test(readFileSync(file, "utf8")))
      .map((file) => path.relative(SRC, file));
    expect(hits).toEqual([]);
  });
});

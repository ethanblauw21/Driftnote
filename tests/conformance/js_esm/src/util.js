/** Adds one. */
export function inc(n) {
  return n + 1;
}

export const LIMIT = 10;

export class Base {
  fail() {
    return LIMIT;
  }
}

export default function main() {
  return inc(1);
}

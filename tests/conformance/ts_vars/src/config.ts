export const LIMIT = 10;
export const QUERY = "MATCH (n) RETURN n";
let cache = new Map();

export function helper() {
  return LIMIT; // reads a module-level variable
}

export function usesQuery() {
  return QUERY.trim(); // reads QUERY; the method call on a string value proves no target
}

export function shadowed() {
  const LIMIT = 3;
  return LIMIT; // a local of the same name: not the module variable
}

export function paramShadow(LIMIT: number) {
  return LIMIT; // a parameter of the same name: not the module variable
}

export function nested() {
  function inner() {
    return cache; // a nested function reads the module variable
  }
  return inner;
}

export function shorthand() {
  return { LIMIT }; // a shorthand property reads LIMIT
}

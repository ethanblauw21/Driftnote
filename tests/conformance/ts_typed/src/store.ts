export interface Rows {
  rows(q: string): string[];
}

export class Store implements Rows {
  rows(q: string): string[] {
    return [q];
  }

  walk(): string[] {
    return this.rows("w");
  }
}

export class Child extends Store {}

export function build(srv: Store) {
  function tool(name: string) {
    return srv.rows(name); // closure over an annotated parameter of the enclosing function
  }
  return tool;
}

export function optional(srv?: Store, other?) {
  other.rows("x"); // no annotation
  return srv.rows("y"); // optional parameter
}

export function unionUndefined(srv: Store | undefined) {
  return srv.walk(); // X | undefined
}

export function inherited(c: Child) {
  return c.walk(); // member inherited from Store
}

export function viaInterface(r: Rows) {
  return r.rows("i"); // an interface method has no body of its own to point at
}

export function localAnnotation() {
  const s: Store = new Store();
  return s.rows("z"); // annotated local
}

export function ambiguous(u: Store | number) {
  return u.rows("q"); // a union of two real types names no single class
}

export function missing(srv: Store) {
  return srv.nope(); // Store defines no such member
}

export function generic(m: Map<string, number>) {
  return m.get("k"); // a global generic type
}

export function constructed() {
  const e = new Store();
  return e.rows("c"); // no annotation: the type is not inferred from the constructor
}

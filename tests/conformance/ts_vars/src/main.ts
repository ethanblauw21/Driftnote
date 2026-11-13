import { LIMIT, helper } from "./config";
import { sep } from "path";

export function run() {
  helper();
  return LIMIT + 1; // reads a variable imported from another module of the repo
}

export function libraryConstant() {
  return sep; // a library's value: not a variable of this repo
}

export function asValue() {
  return [helper]; // a function used as a value: not a variable, so no READS edge
}

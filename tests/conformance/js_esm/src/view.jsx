import { make, Engine } from './engine.mjs';

/**
 * @param {Engine} eng
 */
export function View(eng) {
  eng.step();
  const e = make();
  e.step();
  return <div>{e.run()}</div>;
}

export function build() {
  const e = new Engine();
  e.run();
}

import main, { inc, Base } from './util';
import * as u from './util.js';
import { join } from 'node:path';

export class Engine extends Base {
  step() {
    this.fail();
    return inc(2);
  }

  run() {
    u.inc(3);
    main();
    join('a');
  }
}

export const make = () => new Engine();

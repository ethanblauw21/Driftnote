import makeQueue, { Queue } from './queue.js';
import * as util from './index.js';

export function run(): void {
  const q = makeQueue();
  q.push(1);
  util.twice(2);
  new Queue();
}

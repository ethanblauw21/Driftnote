import { EventEmitter } from 'eventemitter3';
import { clamp, type Opts } from './util.js';

/** A tiny queue. */
export class Queue extends EventEmitter implements Opts {
  #items: number[] = [];

  push(n: number): void {
    this.#items.push(clamp(n));
    this.emit('push');
  }

  drain = (): void => {
    this.push(0);
    console.log('drained');
  };
}

export default function makeQueue(): Queue {
  return new Queue();
}

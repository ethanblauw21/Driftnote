import { Base } from './base';

export class Store extends Base {
  static create(): Store {
    return new Store();
  }

  save(): void {
    super.save();
    this.log('saved');
  }

  name(): string {
    return 'store';
  }
}

function createStore() {
  return Store.create();
}

export default createStore;

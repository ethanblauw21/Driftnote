const LIMIT = 3;

class Base {
  fail() {
    return LIMIT;
  }
}

function helper(x) {
  return x * 2;
}

module.exports = { Base, helper, run: helper, LIMIT };

function Queue() {
  this.items = [];
}

Queue.prototype.push = function (x) {
  this.items.push(x);
  this.drain();
};

Queue.prototype.drain = function () {
  return helper(this.items.length);
};

const proto = {};

proto.send = function send(body) {
  return helper(body);
};

describe('queue', () => {
  const q = new Queue();
  q.push(1);
});

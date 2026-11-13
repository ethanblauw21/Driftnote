const { Base, helper: h } = require('./base');
const base = require('./base.js');
const fs = require('fs');

class Engine extends Base {
  step() {
    this.fail();
    h(1);
    base.run(2);
    fs.readFileSync('x');
  }
}

module.exports = Engine;

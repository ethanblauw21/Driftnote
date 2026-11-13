const Engine = require('./lib/engine.cjs');
const { helper } = require('./lib/base');

exports.start = function () {
  const e = new Engine();
  e.step();
  helper(2);
};

module.exports.stop = () => helper(3);

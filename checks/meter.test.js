const assert = require("node:assert/strict");
const test = require("node:test");
let Meter;
global.AudioWorkletProcessor = class {
  constructor() {
    this.events = [];
    this.port = {postMessage: event => this.events.push(event)};
  }
};
global.registerProcessor = (_, processor) => { Meter = processor; };
require("../transcriber/static/meter.js");

for (const active of [0, 1]) {
  test("speech on stereo channel " + (active + 1), () => {
    const channels = [new Float32Array(128), new Float32Array(128)];
    channels[active].fill(0.25);
    const meter = new Meter({processorOptions: {seconds: 1}});
    for (let i = 0; i < 125; i++) meter.process([channels]);
    assert.ok(meter.events.some(event => event.peak === 0.25));
    const blocks = meter.events.filter(event => event.pcm);
    assert.equal(blocks.length, 1);
    assert.equal(blocks[0].pcm.length, 16000);
    assert.ok(blocks[0].pcm.every(sample => sample > 0));
  });
}

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const text = fs.readFileSync('web/app.js', 'utf8');
const context = vm.createContext({
  Blob, voice: null, sending: false, studioBusy: false, VOICE_LIMIT: 15 * 1024 ** 2,
  retryRecording: null, releaseMic() {}, startVoice: id => ({id}),
  cancelVoice() { context.voice = null; },
  submitVoice(v) { context.submitted = v; },
  window: {MediaRecorder: true},
  MediaRecorder: class {
    static isTypeSupported() { return true; }
    start(interval) { context.interval = interval; }
  }
});
for (const name of ['encodeWav', 'captureBackup', 'keepRecording', 'finishVoice', 'retryVoice']) {
  const start = text.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, name);
  const end = text.indexOf('\n}', start);
  assert.ok(end > start);
  vm.runInContext(text.slice(start, end + 2), context);
}

async function check() {
  for (const rate of [16000, 44100, 48000]) {
    const chunks = [new Float32Array(1024).fill(0.5), new Float32Array(rate - 1024).fill(0.5)];
    const wav = context.encodeWav(chunks, rate);
    const bytes = Buffer.from(await wav.arrayBuffer());
    assert.equal(bytes.toString('ascii', 0, 4), 'RIFF');
    assert.equal(bytes.length, 32044);
    assert.equal(bytes.readUInt16LE(22), 1);
    assert.equal(bytes.readUInt32LE(24), 16000);
    assert.equal(bytes.readUInt16LE(34), 16);
    for (let i = 44; i < bytes.length; i += 2) {
      assert.ok(Math.abs(bytes.readInt16LE(i) - 0.5 * 32767) <= 0.5);
    }
  }
  const now = Date.now();
  const v = context.voice = {
    id: 'reply', query: '?source=web&save=1', rate: 16000, frames: 16000,
    start: now - 1000, stopped: now, lastSignal: now,
    chunks: [new Float32Array(16000).fill(0.2)], parts: [new Blob(['sample'], {type:'audio/webm'})]
  };
  context.captureBackup(v);
  assert.equal(context.interval, 1000);
  context.finishVoice(v);
  assert.equal(context.submitted.clips[0].type, 'audio/wav');
  context.keepRecording(v, '422', true);
  context.retryVoice('reply');
  const backup = context.submitted.clips[0];
  assert.equal(backup.type, 'audio/webm');
  context.keepRecording(context.submitted, 'network');
  context.retryVoice('reply');
  assert.equal(context.submitted.clips[0], backup);
  assert.equal(context.submitted.query, v.query);
  assert.equal(context.retryRecording, null);
}
check().catch(error => { console.error(error); process.exitCode = 1; });

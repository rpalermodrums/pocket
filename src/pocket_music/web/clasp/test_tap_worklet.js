// SPDX-License-Identifier: AGPL-3.0-only
// Opt-in AudioWorklet diagnostic tap served at /clasp/v1/test-tap-worklet.js ONLY when
// Clasp is started with --enable-test-tap (enable_test_tap=True). Eliminates deprecated
// ScriptProcessorNode hooks during automated headless Web Audio integration tests while
// complying strictly with Clasp's Content-Security-Policy (script-src 'self').

class ClaspTestTapProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._recording = false;
    this.port.onmessage = (event) => {
      const msg = event.data || {};
      if (msg.cmd === "start") {
        this._recording = true;
      } else if (msg.cmd === "stop") {
        this._recording = false;
        this.port.postMessage({ type: "stopped" });
      }
    };
  }

  process(inputs) {
    if (this._recording && inputs.length > 0 && inputs[0].length > 0) {
      const ch0 = inputs[0][0];
      if (ch0 && ch0.length > 0) {
        const copy = new Float32Array(ch0.length);
        copy.set(ch0);
        this.port.postMessage({ type: "pcm", samples: copy }, [copy.buffer]);
      }
    }
    return true;
  }
}

registerProcessor("clasp-test-tap-processor", ClaspTestTapProcessor);

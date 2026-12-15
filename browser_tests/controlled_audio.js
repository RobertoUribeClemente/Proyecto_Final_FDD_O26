// Control each asynchronous audio boundary while the real page runs in Firefox.
const calls = (queue) => new Promise((resolve) => queue.push(resolve));
const audioTest = window.audioTest = {
  resumes: [], fetches: [], bodies: [], decodes: [], starts: [], stops: 0, disconnects: 0,
};

window.AudioContext = class extends EventTarget {
  constructor() {
    super();
    audioTest.context = this;
    this.state = "suspended";
    this.currentTime = 0;
  }

  setState(state) {
    this.state = state;
    this.dispatchEvent(new Event("statechange"));
    this.onstatechange?.();
  }

  async resume() {
    this.setState(await calls(audioTest.resumes));
  }

  decodeAudioData() {
    return calls(audioTest.decodes);
  }

  createBufferSource() {
    return {
      connect() {},
      disconnect() { audioTest.disconnects++; },
      start(when, offset, duration) { audioTest.starts.push({ when, offset, duration }); },
      stop() {
        audioTest.stops++;
        if (audioTest.stopThrows) throw new DOMException("Already stopped", "InvalidStateError");
      },
    };
  }
};

window.AnalyserNode = class {
  fftSize = 512;
  connect() {}
  getFloatTimeDomainData() {}
};

const realFetch = window.fetch;
window.fetch = async (url, options) => {
  if (!url.startsWith("/audio/")) return realFetch(url, options);
  audioTest.signal = options.signal;
  // Even an already dispatched result must be ignored after cancellation.
  await calls(audioTest.fetches);
  return { ok: true, arrayBuffer: () => calls(audioTest.bodies) };
};

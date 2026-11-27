async function prepareTone(page, peerKey) {
  await page.evaluate(peerKey => {
    const tracks = window[peerKey].flatMap(p => p.getReceivers())
      .map(r => r.track).filter(t => t?.kind === "audio" && t.readyState === "live");
    if (!tracks.length) throw new Error("未收到远端音轨");
    const context = new AudioContext();
    const silent = context.createGain();
    silent.gain.value = 0;
    silent.connect(context.destination);
    const meters = tracks.map(track => {
      const source = context.createMediaStreamSource(new MediaStream([track]));
      const analyser = context.createAnalyser();
      analyser.fftSize = 2048;
      analyser.smoothingTimeConstant = 0;
      source.connect(analyser);
      analyser.connect(silent);
      return { analyser, source, trackId: track.id };
    });
    window.testAudio = { context, meters };
    document.addEventListener("keydown", () => context.resume(), { once: true });
  }, peerKey);
  await page.keyboard.press("Shift");
  await page.waitForFunction(() => window.testAudio.context.state === "running");
  await page.evaluate(async () => {
    const { context, meters } = window.testAudio;
    for (let i = 0; i < 8; i++) {
      await new Promise(resolve => setTimeout(resolve, 25));
      for (const meter of meters) {
        const bins = new Float32Array(meter.analyser.frequencyBinCount);
        meter.analyser.getFloatFrequencyData(bins);
        const baseline = [770, 1336].map(hz => {
          const bin = Math.round(hz * meter.analyser.fftSize / context.sampleRate);
          return Math.max(...bins.slice(bin - 1, bin + 2));
        });
        meter.baseline = Math.max(meter.baseline ?? -100, ...baseline);
      }
    }
  });
}

async function readTone(page) {
  const result = await page.waitForFunction(() => {
    const { context, meters } = window.testAudio;
    for (const meter of meters) {
      const { analyser, trackId } = meter;
      const bins = new Float32Array(analyser.frequencyBinCount);
      analyser.getFloatFrequencyData(bins);
      const power = hz => {
        const bin = Math.round(hz * analyser.fftSize / context.sampleRate);
        return Math.max(...bins.slice(bin - 1, bin + 2));
      };
      const low = power(770), high = power(1336);
      const peak = Math.max(...bins);
      if (Number.isFinite(peak) && (!window.testPeak || window.testPeak.peak < peak)) {
        window.testPeak = { peak, frequency: bins.indexOf(peak) * context.sampleRate / analyser.fftSize,
                            low, high, middle: power(1000) };
      }
      const limit = Math.max(meter.baseline, power(1000), power(600), power(1600)) + 12;
      if (low > limit && high > limit) return { lowDb: low, highDb: high, sampleRate: context.sampleRate, trackId, baselineDb: meter.baseline, thresholdDb: limit };
    }
    return false;
  }, null, { timeout: 8000, polling: 25 });
  const tone = await result.jsonValue();
  // 等待同一测试音结束，使下一次连接的背景采样独立。
  await page.waitForFunction(({trackId, thresholdDb}) => {
    const { context, meters } = window.testAudio;
    const { analyser } = meters.find(m => m.trackId === trackId);
    const bins = new Float32Array(analyser.frequencyBinCount);
    analyser.getFloatFrequencyData(bins);
    return [770, 1336].every(hz => {
      const bin = Math.round(hz * analyser.fftSize / context.sampleRate);
      return Math.max(...bins.slice(bin - 1, bin + 2)) < thresholdDb;
    });
  }, tone, { timeout: 8000 });
  return tone;
}

module.exports = { prepareTone, readTone };

class VoiceMicrophone extends AudioWorkletProcessor {
    constructor() {
        super();
        this.phase = 0;
        this.sum = 0;
        this.count = 0;
        this.chunk = new Int16Array(960);
        this.offset = 0;
    }

    process(inputs) {
        const samples = inputs[0]?.[0];
        if (!samples) return true;
        for (const sample of samples) {
            this.sum += sample;
            this.count++;
            this.phase += 16000;
            if (this.phase < sampleRate) continue;
            this.phase -= sampleRate;
            const average = Math.max(-1, Math.min(1, this.sum / this.count));
            this.chunk[this.offset++] = average * (average < 0 ? 32768 : 32767);
            this.sum = this.count = 0;
            if (this.offset === this.chunk.length) {
                this.port.postMessage(this.chunk.buffer, [this.chunk.buffer]);
                this.chunk = new Int16Array(960);
                this.offset = 0;
            }
        }
        return true;
    }
}

registerProcessor('voice-microphone', VoiceMicrophone);

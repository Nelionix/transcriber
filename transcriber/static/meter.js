class SpeechMeter extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.buffer=new Int16Array(16000*options.processorOptions.seconds);
    this.at=this.quiet=this.peak=this.tick=0;
    this.voice=false;
  }
  process(inputs) {
    const channels=inputs[0];
    if(!channels?.length) return true;
    for(let i=0;i<channels[0].length;i++) {
      let s=0;
      for(const channel of channels) {
        this.peak=Math.max(this.peak,Math.abs(channel[i]));
        s+=channel[i];
      }
      s/=channels.length;
      this.buffer[this.at++]=Math.max(-32768,Math.min(32767,Math.round(s*32767)));
      if(Math.abs(s)>.018) { this.voice=true; this.quiet=0; }
      else this.quiet++;
      if(this.at>=this.buffer.length || (this.voice && this.at>=16000 && this.quiet>=9600)) {
        if(this.voice) this.port.postMessage({pcm:this.buffer.slice(0,this.at)});
        this.voice=false;
        this.at=this.quiet=0;
      }
    }
    if(++this.tick===12) {
      this.port.postMessage({peak:this.peak});
      this.tick=this.peak=0;
    }
    return true;
  }
}
registerProcessor("speech-meter",SpeechMeter);

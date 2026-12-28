package io.github.nelionix.transcriber;

import android.content.Context;
import android.media.*;
import android.net.Uri;
import java.nio.*;
import java.util.Arrays;
import java.util.function.Consumer;

final class Audio {
    private static final int RATE = 16000;
    private final float[] chunk = new float[20 * RATE];
    private final SpeechEngine recognizer;
    private final Consumer<String> result;
    private int used, quiet, step;
    private long position;
    private double sum;
    private int count;

    Audio(SpeechEngine recognizer, Consumer<String> result) {
        this.recognizer = recognizer;
        this.result = result;
    }

    private void flush() throws Exception {
        if (used < 1600 && position == 0) throw new IllegalArgumentException();
        if (used >= 1600) {
            String text = recognizer.recognize(Arrays.copyOf(chunk,used));
            if (!text.isEmpty()) result.accept(String.format(java.util.Locale.ROOT,
                "%02d:%02d  %s\n\n",position/RATE/60,position/RATE%60,text));
        }
        position += used;
        used = quiet = 0;
    }

    // Average interleaved channels and integrate downsampled frames across codec buffers.
    private void consume(ByteBuffer data, MediaFormat format) throws Exception {
        int rate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE);
        int channels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT);
        int enc = format.containsKey(MediaFormat.KEY_PCM_ENCODING)
            ? format.getInteger(MediaFormat.KEY_PCM_ENCODING) : AudioFormat.ENCODING_PCM_16BIT;
        boolean fp = enc == AudioFormat.ENCODING_PCM_FLOAT;
        if ((!fp && enc != AudioFormat.ENCODING_PCM_16BIT) || rate<4000 || channels<1 || channels>32)
            throw new IllegalArgumentException();
        data.order(ByteOrder.nativeOrder());
        while (data.remaining() >= channels*(fp ? 4 : 2)) {
            float value=0;
            for (int c=0;c<channels;c++) value += fp ? data.getFloat() : data.getShort()/32768f;
            value /= channels;
            sum += value;
            count++;
            step += RATE;
            if (step < rate) continue;
            float sample = (float)(sum/count);
            sum = count = 0;
            while (step>=rate) {
                step -= rate;
                chunk[used++] = sample;
                quiet = Math.abs(sample)<0.008 ? quiet+1 : 0;
                if (used==chunk.length || (used>10*RATE && quiet>RATE/5)) flush();
            }
        }
    }

    void decode(Context context, Uri uri) throws Exception {
        MediaExtractor extractor = new MediaExtractor();
        MediaCodec codec = null;
        try {
            extractor.setDataSource(context,uri,null);
            for (int i=0;i<extractor.getTrackCount();i++) {
                MediaFormat input = extractor.getTrackFormat(i);
                String mime = input.getString(MediaFormat.KEY_MIME);
                if (mime==null || !mime.startsWith("audio/")) continue;
                extractor.selectTrack(i);
                if (mime.equals("audio/raw")) {
                    ByteBuffer buf=ByteBuffer.allocateDirect(1024*1024);
                    while (!Thread.currentThread().isInterrupted()) {
                        buf.clear();
                        int n=extractor.readSampleData(buf,0);
                        if (n<0) break;
                        buf.position(0);
                        buf.limit(n);
                        consume(buf,input);
                        if (!extractor.advance()) break;
                    }
                    flush();
                    return;
                }
                codec=MediaCodec.createDecoderByType(mime);
                codec.configure(input,null,null,0);
                codec.start();
                break;
            }
            if (codec==null) throw new IllegalArgumentException();
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            boolean eof=false;
            while (!Thread.currentThread().isInterrupted()) {
                int index=eof ? -1 : codec.dequeueInputBuffer(10000);
                if (index>=0) {
                    ByteBuffer in=codec.getInputBuffer(index);
                    in.clear();
                    int bytes=extractor.readSampleData(in,0);
                    eof=bytes<0;
                    codec.queueInputBuffer(index,0,Math.max(0,bytes),eof?0:extractor.getSampleTime(),
                        eof?MediaCodec.BUFFER_FLAG_END_OF_STREAM:0);
                    if (!eof) extractor.advance();
                }
                index=codec.dequeueOutputBuffer(info,10000);
                if (index<0) continue;
                if (info.size>0) {
                    ByteBuffer out=codec.getOutputBuffer(index);
                    out.position(info.offset);
                    out.limit(info.offset+info.size);
                    consume(out,codec.getOutputFormat(index));
                }
                codec.releaseOutputBuffer(index,false);
                if ((info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM)!=0) {
                    flush();
                    return;
                }
            }
        } finally {
            if (codec!=null) codec.release();
            extractor.release();
        }
    }
}
